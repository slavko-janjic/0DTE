"""A ridge model of the 10:30 direction that also sees breadth, chips, bonds,
the dollar and high-yield credit.

Spec (committed before the data was downloaded):
docs/superpowers/specs/2026-12-22-learned-morning-design.md. Trained on the
simulated option label for 2016-2023, examined once on real option prices from
2024. Pure functions; research.py loads the data and prints.
"""
from collections import Counter
from datetime import date
from typing import NamedTuple

import numpy as np

from analytics import session_lab
from data.history import ET

SECTORS = ("XLB", "XLE", "XLF", "XLI", "XLK", "XLP", "XLU", "XLV", "XLY")
SYMBOLS = SECTORS + ("RSP", "SMH", "TLT", "UUP", "HYG")
OWN = ("trail30", "orb15", "session_move")
INPUTS = OWN + ("breadth", "equal_weight", "chips", "bonds", "dollar", "credit")
TRAIN_YEARS = range(2016, 2024)
PENALTIES = (0.01, 0.1, 0.3, 1, 3, 10, 30)
HURDLE = 3.4                    # % of premium: what a 10:30 coin flip really loses
MIN_DAYS = 100
FLOOR = session_lab.noise_floor(18)


class Row(NamedTuple):
    ticker: str
    day: date
    x: tuple                    # one value per INPUTS
    y: float                    # a call's excess over the coin, % of premium


# --- inputs ----------------------------------------------------------------------------

def moves_since_open(rows: list) -> dict:
    """{day: 09:30 open to the last price before 10:30} from 30-minute bars."""
    opens, lasts = {}, {}
    for ts, open_, _, _, close, _ in rows:
        local = ts.astimezone(ET)
        if (local.hour, local.minute) == (9, 30):
            opens[local.date()] = open_
        elif (local.hour, local.minute) == (10, 0):
            lasts[local.date()] = close
    return {d: lasts[d] / opens[d] - 1 for d in opens if d in lasts}


def sized(moves: dict, days: list) -> dict:
    """{day: clip(move / (2 x median of the previous 20))} over `days` (complete
    sessions, oldest first)."""
    out, past = {}, []
    for day in days:
        if day not in moves:
            continue
        normal = session_lab.median_abs(past)
        if normal:
            out[day] = max(-1.0, min(1.0, moves[day] / (2 * normal)))
        past.append(moves[day])
    return out


def breadth(moves: dict, day: date) -> float | None:
    """(sectors up - sectors down) / 9 since the open; None unless all are known."""
    values = [moves.get(s, {}).get(day) for s in SECTORS]
    if None in values:
        return None
    return sum((v > 0) - (v < 0) for v in values) / len(SECTORS)


def market_inputs(moves: dict, spy: dict, days: list) -> dict:
    """{day: {'breadth', 'equal_weight', 'chips', 'bonds', 'dollar', 'credit'}}
    for the days on which all six are known. moves: {symbol: {day: move}}."""
    gap = {d: m - spy[d] for d, m in moves["RSP"].items() if d in spy}
    parts = {"equal_weight": sized(gap, days), "chips": sized(moves["SMH"], days),
             "bonds": sized(moves["TLT"], days), "dollar": sized(moves["UUP"], days),
             "credit": sized(moves["HYG"], days)}
    out = {}
    for day in days:
        row = {"breadth": breadth(moves, day), **{k: v.get(day) for k, v in parts.items()}}
        if None not in row.values():
            out[day] = row
    return out


def input_row(own: dict, market: dict | None) -> tuple | None:
    """The nine inputs in INPUTS order; None when any is unknown."""
    if market is None:
        return None
    values = tuple({**own, **market}.get(k) for k in INPUTS)
    return None if None in values else values


# --- model -------------------------------------------------------------------------------

def day_weights(rows: list) -> np.ndarray:
    """Each day counts once, split between its tickers."""
    count = Counter(r.day for r in rows)
    return np.array([1.0 / count[r.day] for r in rows])


def _solve(rows: list, penalty: float, used: slice) -> np.ndarray:
    x, y, w = np.array([r.x[used] for r in rows]), np.array([r.y for r in rows]), day_weights(rows)
    return np.linalg.solve(x.T @ (x * w[:, None]) + penalty * w.sum() * np.eye(x.shape[1]),
                           x.T @ (w * y))


def out_of_year(rows: list, penalty: float, used: slice = slice(None)) -> dict:
    """{(ticker, day): prediction} by a model that never saw that year."""
    out = {}
    for year in sorted({r.day.year for r in rows}):
        beta = _solve([r for r in rows if r.day.year != year], penalty, used)
        out.update({(r.ticker, r.day): float(np.dot(r.x[used], beta))
                    for r in rows if r.day.year == year})
    return out


def fit(rows: list, used: slice = slice(None)) -> dict:
    """{'penalty', 'weights', 'errors'}: the penalty with the lowest
    leave-one-year-out squared error, then one fit on everything."""
    w = day_weights(rows)
    errors = {}
    for penalty in PENALTIES:
        predicted = out_of_year(rows, penalty, used)
        miss = np.array([r.y - predicted[(r.ticker, r.day)] for r in rows])
        errors[penalty] = float(np.average(miss ** 2, weights=w))
    best = min(errors, key=errors.get)
    return {"penalty": best, "weights": [float(b) for b in _solve(rows, best, used)], "errors": errors,
            "nothing": float(np.average(np.array([r.y for r in rows]) ** 2, weights=w))}


def predict(weights: list, x: tuple) -> float:
    return float(np.dot(x[:len(weights)], weights))


def decide(prediction: float, hurdle: float = HURDLE) -> float:
    """The prediction when it covers the cost of a trade, else 0 (stand aside)."""
    return prediction if abs(prediction) >= hurdle else 0.0


def verdict(excess: dict, net: dict, early: float | None, early_base: float | None) -> str:
    """PASS / PROMISING / NO as the spec defines them. `excess` and `net` are
    option_replay.summarize results."""
    steady = all(y["mean"] is not None and y["mean"] > 0 for y in excess["years"].values())
    if excess["days"] < MIN_DAYS or not steady or net["mean"] is None or net["mean"] <= 0:
        return "NO"
    if excess["t"] >= FLOOR:
        return "PASS"
    return "PROMISING" if early is not None and early_base is not None and early > early_base else "NO"
