"""The all-day share rule (docs/superpowers/specs/2026-12-22-all-day-shares-design.md)."""
from datetime import date, timedelta

import pytest

from analytics import all_day_shares as ads
from analytics.session_lab import Bar, Session


def _session(day, price_at, volume=100.0):
    """A full session whose bar m opens and closes at price_at(m)."""
    s = Session(day)
    for m in range(390):
        p = price_at(m)
        s.bars[m] = Bar(p, p, p, p, volume)
    return s


def _history(n=14, wiggle=0.01, last=100.0):
    """n sessions opening at 100 and sitting `wiggle` higher, closing at `last`."""
    start = date(2025, 1, 1)
    return [_session(start + timedelta(days=i),
                     lambda m: 100.0 if m == 0 else (last if m == 389 else 100 * (1 + wiggle)))
            for i in range(n)]


TODAY = date(2025, 2, 3)


def _run(price_at, step=30, history=None):
    return ads.replay((history or _history()) + [_session(TODAY, price_at)], step)[-1]


def test_no_result_until_fourteen_complete_sessions_exist():
    assert ads.replay(_history(14)) == []
    assert [d.day for d in ads.replay(_history(14) + [_session(TODAY, lambda m: 100.0)])] == [TODAY]


def test_a_quiet_day_never_trades():
    assert _run(lambda m: 100.5).trades == []


def test_a_move_beyond_normal_is_followed_to_the_close():
    # +2% from minute 45: seen at the 10:30 check, held to 16:00
    day = _run(lambda m: 100.0 if m < 45 else (103.0 if m == 389 else 102.0 + m / 1000))
    (t,) = day.trades
    assert (t.side, t.entry_minute, t.exit_minute) == (1, 60, 390)
    assert t.gross == pytest.approx(103.0 / 102.06 - 1)


def test_the_decision_never_sees_the_bar_it_fills_on():
    # the jump happens in the bar starting at 10:30: acted on at 11:00
    (t,) = _run(lambda m: 100.0 if m < 60 else 102.0 + m / 1000).trades
    assert t.entry_minute == 90


def test_it_gets_out_when_the_move_falls_back_and_can_turn_short():
    def price(m):
        return 100.0 if m < 45 else 102.0 + m / 1000 if m < 100 else 100.0 if m < 160 else 97.0
    assert [(t.side, t.entry_minute, t.exit_minute) for t in _run(price).trades] == [
        (1, 60, 120), (-1, 180, 390)]


def test_a_straight_reversal_flips_at_one_check():
    day = _run(lambda m: 100.0 if m < 45 else 102.0 + m / 1000 if m < 100 else 97.0)
    assert [(t.side, t.entry_minute, t.exit_minute) for t in day.trades] == [(1, 60, 120), (-1, 120, 390)]


def test_a_gap_widens_the_band_to_the_previous_close():
    # opens at 100 after a 104 close: +2% on the day is still inside the gap
    assert _run(lambda m: 100.0 if m < 45 else 102.0 + m / 1000, history=_history(last=104.0)).trades == []


def test_beyond_the_band_but_below_vwap_is_flat():
    # spikes to 110 early, then settles at 102: above the line, below VWAP
    day = _run(lambda m: 100.0 if m == 0 else 110.0 if m < 50 else 102.0)
    assert [(t.side, t.entry_minute, t.exit_minute) for t in day.trades] == [(1, 30, 60)]


def test_costs_are_charged_per_side():
    day = ads.Day(TODAY, [ads.Trade(1, 60, 120, 0.01), ads.Trade(-1, 120, 390, -0.002)], 0.0)
    assert day.net(1.25) == pytest.approx(0.008 - 4 * 1.25e-4)
    assert day.net(0) == pytest.approx(0.008)


@pytest.mark.parametrize("mean, t, after, stress, expected", [
    (1, 2.0, 1, 1, "PASS"), (1, 1.9, 1, 1, "PROMISING"), (1, 2.5, 1, -1, "PROMISING"),
    (1, 2.5, -1, 1, "NO"), (-1, -2.5, 1, 1, "NO")])
def test_verdicts(mean, t, after, stress, expected):
    assert ads.verdict(mean, t, after, stress) == expected
