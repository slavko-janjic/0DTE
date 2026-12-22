"""The strong-morning filter test (docs/superpowers/specs/2026-12-22-strong-morning-design.md)."""
from datetime import date

import pytest

from analytics import strong_morning as sm

D = date(2025, 3, 3)


def _signals(spy, qqq):
    return {("SPY", D): {"trail30": spy}, ("QQQ", D): {"trail30": qqq}}


def test_strong_keeps_a_median_size_move_and_drops_a_smaller_one():
    out = sm.variants(_signals(0.5, -0.49))
    assert out[("SPY", D)]["V1 strong"] == 0.5
    assert out[("QQQ", D)]["V1 strong"] == 0.0


def test_agree_needs_both_tickers_on_the_same_side():
    assert sm.variants(_signals(0.1, 0.9))[("SPY", D)]["V2 agree"] == 0.1
    assert sm.variants(_signals(-0.1, -0.9))[("QQQ", D)]["V2 agree"] == -0.9
    assert sm.variants(_signals(0.9, -0.9))[("SPY", D)]["V2 agree"] == 0.0


@pytest.mark.parametrize("other", [None, 0.0])
def test_an_unknown_or_flat_other_ticker_is_not_agreement(other):
    assert sm.variants(_signals(0.9, other))[("SPY", D)]["V2 agree"] == 0.0


def test_a_missing_other_ticker_is_not_agreement():
    assert sm.variants({("SPY", D): {"trail30": 0.9}})[("SPY", D)]["V2 agree"] == 0.0


def test_both_needs_its_own_strength_and_only_the_others_side():
    out = sm.variants(_signals(0.8, 0.1))
    assert out[("SPY", D)]["V3 both"] == 0.8           # QQQ is weak but agrees
    assert out[("QQQ", D)]["V3 both"] == 0.0           # weak itself


def test_an_unknown_score_stands_aside_everywhere():
    row = sm.variants(_signals(None, 0.9))[("SPY", D)]
    assert not any(row[t] for t in sm.TESTS)


def _summary(mean, t, years):
    return {"mean": mean, "t": t, "years": {y: {"mean": v} for y, v in zip((2024, 2025, 2026), years)}}


@pytest.mark.parametrize("excess, net, early, base, expected", [
    ((6, 2.39, (5, 5, 5)), 1.0, None, 2.0, "PASS"),
    ((6, 2.37, (5, 5, 5)), 1.0, 3.0, 2.0, "PROMISING"),
    ((6, 2.37, (5, 5, 5)), 1.0, 2.0, 2.0, "NO"),       # no better than trail30 before 2024
    ((6, 3.00, (9, 9, -1)), 1.0, 3.0, 2.0, "NO"),      # a losing year
    ((6, 3.00, (5, 5, 5)), -0.1, 3.0, 2.0, "NO"),      # doesn't beat costs
])
def test_verdicts(excess, net, early, base, expected):
    assert sm.verdict(_summary(*excess), {"mean": net}, early, base) == expected


def test_the_floor_counts_every_real_price_test():
    assert sm.FLOOR == pytest.approx(2.38, abs=0.005)


def test_welch_compares_two_groups():
    assert sm.welch([1, 2, 3], [1, 2, 3]) == 0
    assert sm.welch([11, 12, 13], [1, 2, 3]) > 5
    assert sm.welch([1], [1, 2]) is None
