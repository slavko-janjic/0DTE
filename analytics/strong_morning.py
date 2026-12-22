"""Does trail30@10:30 pay only on strong or agreed mornings? Three pre-registered
filters on the real-price replay.

Spec (committed before any result): docs/superpowers/specs/2026-12-22-strong-morning-design.md.
Pure functions; research.py loads the data and prints.
"""
import math
import statistics

from analytics import session_lab

TESTS = ("V1 strong", "V2 agree", "V3 both")
BASE = "trail30"
STRONG = 0.5                                # |score| of a median-size 10:00-10:30 move
FLOOR = session_lab.noise_floor(17)         # every test run on real option prices so far
EARLY_YEARS = (2016, 2023)                  # the simulated check: before the replay window


def variants(signals: dict) -> dict:
    """{(ticker, day): {'trail30', 'V1 strong', 'V2 agree', 'V3 both'}} from
    {(ticker, day): {'trail30': score}}; 0 stands aside."""
    by_day: dict = {}
    for (ticker, day), scores in signals.items():
        by_day.setdefault(day, {})[ticker] = scores.get(BASE)
    out = {}
    for day, scores in by_day.items():
        for ticker, score in scores.items():
            others = [s for t, s in scores.items() if t != ticker]
            strong = score is not None and abs(score) >= STRONG
            agree = bool(score) and bool(others) and all(s and (s > 0) == (score > 0) for s in others)
            out[(ticker, day)] = {BASE: score,
                                  "V1 strong": score if strong else 0.0,
                                  "V2 agree": score if agree else 0.0,
                                  "V3 both": score if strong and agree else 0.0}
    return out


def verdict(excess: dict, net: dict, early: float | None, early_base: float | None) -> str:
    """PASS / PROMISING / NO, as the spec defines them. `excess` and `net` are
    option_replay.summarize results; `early` and `early_base` the 2016-2023
    simulated excess of the filter and of unfiltered trail30."""
    steady = all(y["mean"] is not None and y["mean"] > 0 for y in excess["years"].values())
    if not steady or net["mean"] is None or net["mean"] <= 0:
        return "NO"
    if excess["t"] >= FLOOR:
        return "PASS"
    return "PROMISING" if early is not None and early_base is not None and early > early_base else "NO"


def welch(a: list, b: list) -> float | None:
    """t of mean(a) - mean(b), unequal variances."""
    if len(a) < 2 or len(b) < 2:
        return None
    se = math.sqrt(statistics.variance(a) / len(a) + statistics.variance(b) / len(b))
    return (statistics.fmean(a) - statistics.fmean(b)) / se if se else 0.0
