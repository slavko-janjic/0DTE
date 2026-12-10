"""The pre-registered EMA short-0DTE replay
(docs/superpowers/specs/2026-12-10-ema-short-0dte-design.md): the EMA, the side,
the trades on made-up option bars, and the costs."""
import random
from datetime import date

import pytest

from analytics import ema_short as es


def test_ema_runs_across_sessions():
    # alpha 2/201, seeded with the first close, carried from one session into the next
    emas = es.ema_series([(date(2026, 1, 5), {0: 100.0, 1: 102.0}), (date(2026, 1, 6), {0: 104.0})])
    a = 2 / 201
    first = 100.0
    second = first + a * (102.0 - first)
    assert emas[date(2026, 1, 5)] == {0: first, 1: pytest.approx(second)}
    assert emas[date(2026, 1, 6)][0] == pytest.approx(second + a * (104.0 - second))


def test_side_above_below_and_ties_keep_the_last():
    closes = {0: 101.0, 1: 99.0, 2: 100.0, 3: 102.0}
    emas = {0: 100.0, 1: 100.0, 2: 100.0, 3: 100.0}
    assert es.sides(closes, emas) == {0: "above", 1: "below", 2: "below", 3: "above"}


def test_contracts_cover_the_day_with_a_strike_either_side():
    closes = {m: 100.2 for m in range(380)} | {50: 102.6, 200: 98.4, 377: 110.0}   # 377 is after 15:45
    got = es.contracts_needed(closes)
    assert got == {(side, float(k)) for k in range(97, 105) for side in ("call", "put")}


def flat_bars(price, minutes=range(390)):
    return {m: price for m in minutes}


def test_one_side_all_day_sells_once_and_buys_back_at_15_50():
    closes = {m: 100.0 + m * 0.001 for m in range(390)}
    emas = {m: 99.0 for m in range(390)}                      # always above -> short the put
    legbars = {("put", 100.0): {1: 2.00} | {m: 0.50 for m in range(2, 390)}}
    day = es.simulate_day(closes, emas, legbars, h=0.01, fees=2.10)
    assert [(p.side, p.strike, p.entry_minute, p.exit_minute) for p in day.positions] == \
        [("put", 100.0, 1, 380)]
    p = day.positions[0]
    assert (p.sell, p.buy) == (pytest.approx(1.99), pytest.approx(0.51))
    assert day.pnl == pytest.approx((1.99 - 0.51) * 100 - 2.10)


def test_a_cross_buys_back_and_sells_the_other_side_at_the_new_atm_strike():
    closes = {m: 100.0 for m in range(390)} | {m: 101.2 for m in range(10, 390)}
    emas = {m: 100.5 for m in range(390)}                     # below until bar 9, above from bar 10
    legbars = {("call", 100.0): flat_bars(1.0), ("put", 101.0): flat_bars(1.5)}
    day = es.simulate_day(closes, emas, legbars, h=0.0, fees=0.0)
    assert [(p.side, p.strike, p.entry_minute, p.exit_minute) for p in day.positions] == \
        [("call", 100.0, 1, 11), ("put", 101.0, 11, 380)]


def test_no_new_position_after_15_45_but_a_late_cross_still_closes():
    closes = {m: 100.0 for m in range(390)} | {m: 99.0 for m in range(376, 390)}
    emas = {m: 99.5 for m in range(390)}                      # above, then below at bar 376
    legbars = {("put", 100.0): flat_bars(1.0), ("call", 99.0): flat_bars(1.0)}
    day = es.simulate_day(closes, emas, legbars, h=0.0, fees=0.0)
    assert [(p.side, p.entry_minute, p.exit_minute) for p in day.positions] == [("put", 1, 377)]


def test_missing_entry_bar_skips_until_the_next_cross():
    closes = {m: 100.0 for m in range(390)} | {m: 98.8 for m in range(20, 390)}
    emas = {m: 99.5 for m in range(390)}
    legbars = {("put", 100.0): {m: 1.0 for m in range(30, 390)},   # nothing until 10:00
               ("call", 99.0): flat_bars(1.0)}
    day = es.simulate_day(closes, emas, legbars, h=0.0, fees=0.0)
    assert day.skips == 1
    assert [(p.side, p.entry_minute) for p in day.positions] == [("call", 21)]


def test_entry_takes_the_first_bar_within_five_minutes():
    closes = {m: 100.0 for m in range(390)}
    emas = {m: 99.0 for m in range(390)}
    legbars = {("put", 100.0): {4: 2.0} | {m: 1.0 for m in range(5, 390)}}
    day = es.simulate_day(closes, emas, legbars, h=0.0, fees=0.0)
    assert day.positions[0].entry_minute == 4 and day.skips == 0


def test_buy_back_with_no_bar_after_uses_the_last_earlier_one():
    closes = {m: 100.0 for m in range(390)}
    emas = {m: 99.0 for m in range(390)}
    legbars = {("put", 100.0): {m: 1.0 for m in range(1, 300)}}  # stops printing after 14:30
    day = es.simulate_day(closes, emas, legbars, h=0.0, fees=0.0)
    assert day.positions[0].buy == 1.0 and day.fallbacks == 1


def test_random_side_control_keeps_the_change_times_and_strikes():
    closes = {m: 100.0 for m in range(390)} | {m: 101.2 for m in range(10, 390)}
    emas = {m: 100.5 for m in range(390)}
    legbars = {(s, k): flat_bars(1.0) for s in ("call", "put") for k in (100.0, 101.0)}
    day = es.simulate_day(closes, emas, legbars, h=0.0, fees=0.0, coin=random.Random(1))
    assert [(p.strike, p.entry_minute, p.exit_minute) for p in day.positions] == \
        [(100.0, 1, 11), (101.0, 11, 380)]


def test_margin_is_a_fifth_of_the_share_plus_the_premium():
    assert es.margin(650.0, 3.0) == pytest.approx(0.20 * 650 * 100 + 300)


def test_usable_day():
    assert not es.DayResult(positions=[], skips=4, fallbacks=0).usable
    assert es.DayResult(positions=[], skips=3, fallbacks=0).usable is False      # no trades at all
    assert es.DayResult(positions=[es.Position("put", 1.0, 1, 1.0, 380, 0.5, 2.1)], skips=3,
                        fallbacks=0).usable


def test_verdicts():
    assert es.verdict(mean=10, t=2.5, every_year=True, stress_mean=5) == "PASS"
    assert es.verdict(mean=10, t=2.5, every_year=True, stress_mean=-1) == "PASS (fragile)"
    assert es.verdict(mean=10, t=2.5, every_year=False, stress_mean=5) == "INCONCLUSIVE"
    assert es.verdict(mean=10, t=1.0, every_year=True, stress_mean=5) == "INCONCLUSIVE"
    assert es.verdict(mean=-10, t=-1.0, every_year=False, stress_mean=-5) == "FAIL"
    assert es.verdict(mean=-10, t=-3.0, every_year=False, stress_mean=-5) == "FAIL (reliably loses)"
