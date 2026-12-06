"""option_replay: the real-price replay's contracts, fills, exits, spread
positions and verdicts (spec 2026-12-06-real-price-replay-design.md)."""
from datetime import date

import pytest

from analytics import option_replay as r

H = {"1000": 0.01, "1030": 0.01, "exit": 0.005}


def flat(price: float, start: int = 0, end: int = 390) -> dict:
    return {m: price for m in range(start, end)}


# --- contracts -----------------------------------------------------------------------

def test_occ_symbols_match_alpacas_format():
    assert r.occ_symbol("SPY", date(2024, 2, 16), "call", 500.0) == "SPY240216C00500000"
    assert r.occ_symbol("QQQ", date(2026, 12, 4), "put", 655.0) == "QQQ261204P00655000"


def test_strikes_round_half_up_and_wings_are_one_percent():
    assert r.nearest_strike(500.5) == 501.0
    assert r.nearest_strike(500.49) == 500.0
    assert r.wing_width(500.0) == 5.0
    assert r.wing_width(649.0) == 6.0
    s = r.structure_strikes(600.2)
    assert (s["k"], s["w"]) == (600.0, 6.0)
    assert (s["condor_call"], s["condor_put"]) == (603.0, 597.0)
    assert (s["condor_call_wing"], s["condor_put_wing"]) == (606.0, 594.0)


def test_contracts_needed_covers_every_leg():
    need = r.contracts_needed(500.2, 502.7)
    assert {("call", 500.0), ("put", 500.0), ("call", 503.0), ("put", 503.0),
            ("call", 508.0), ("put", 498.0)} <= need
    assert ("call", 505.0) in need and ("put", 500.0) in need    # condor shorts at +-0.5%


# --- prices --------------------------------------------------------------------------

def test_entry_takes_the_next_bar_within_three_minutes_else_skips():
    assert r.entry_bar({60: 1.0}, 60) == (60, 1.0)
    assert r.entry_bar({63: 1.1}, 60) == (63, 1.1)
    assert r.entry_bar({64: 1.1}, 60) is None


def test_cutoff_prefers_the_bar_then_the_latest_before_then_the_first_after():
    assert r.cutoff_bar({357: 1.0, 360: 2.0}, 360, after=60) == 2.0
    assert r.cutoff_bar({357: 1.0, 362: 2.0}, 360, after=60) == 1.0
    assert r.cutoff_bar({362: 2.0}, 360, after=60) == 2.0
    assert r.cutoff_bar({366: 2.0}, 360, after=60) is None
    assert r.cutoff_bar({356: 1.0}, 360, after=358) is None     # never the entry side of it


def test_single_trade_fills_at_vwap_plus_h_and_marks_at_vwap_minus_h():
    bars = flat(1.00, 60, 361)
    t = r.single_trade(bars, "call", 60, r.EXIT_SETS["E1"], 0.01, 0.005, fees=0.0)
    assert t.exit_reason == "time_cutoff" and t.exit_minute == 360
    assert t.basis == pytest.approx(1.01)
    assert t.pnl == pytest.approx((0.995 - 1.01) * 100)
    assert t.ret_pct == pytest.approx((0.995 - 1.01) / 1.01 * 100)


def test_fees_come_off_as_percent_of_premium():
    bars = flat(1.00, 60, 361)
    t = r.single_trade(bars, "call", 60, r.EXIT_SETS["E1"], 0.0, 0.0, fees=2.10)
    assert t.pnl == pytest.approx(-2.10)
    assert t.ret_pct == pytest.approx(-2.10)


def test_target_and_stop_fire_through_the_apps_own_exits():
    up = {**flat(1.00, 60, 100), **flat(1.60, 100, 391)}
    t = r.single_trade(up, "call", 60, r.E0, 0.0, 0.0, 0.0)
    assert t.exit_reason == "profit_target" and t.exit_minute == 100
    down = {**flat(1.00, 60, 100), **flat(0.60, 100, 391)}
    assert r.single_trade(down, "put", 60, r.E0, 0.0, 0.0, 0.0).exit_reason == "stop_loss"
    # target only: the fall is held to 15:30
    assert r.single_trade(down, "put", 60, r.EXIT_SETS["E3"], 0.0, 0.0, 0.0).exit_reason == "time_cutoff"


def test_early_out_exits_at_1130():
    t = r.single_trade(flat(1.0, 60, 391), "call", 60, r.EXIT_SETS["E2"], 0.0, 0.0, 0.0)
    assert (t.exit_reason, t.exit_minute) == ("time_cutoff", 120)


def test_a_stale_price_cannot_trigger_an_exit_but_a_missing_minute_carries_forward():
    # the leg goes quiet after a crash print; minutes > 5 after the last print don't check
    bars = {60: 1.0, 61: 1.0, 362: 1.0}
    bars[62] = 1.0
    t = r.single_trade(bars, "call", 60, r.E0, 0.0, 0.0, 0.0)
    assert t.exit_reason == "time_cutoff"
    # a print 3 minutes ago still counts: the late-session stop sees it
    late = {60: 1.0, 300: 0.7}
    t = r.single_trade(late, "call", 60, r.E0, 0.0, 0.0, 0.0)
    assert t.exit_reason == "time_decay_stop" and t.exit_minute == 300


def test_no_entry_bar_means_no_trade():
    assert r.single_trade({70: 1.0}, "call", 60, r.E0, 0.0, 0.0, 0.0) is None


# --- spreads -------------------------------------------------------------------------

def test_butterfly_credit_risk_and_pnl():
    short_c, short_p = flat(3.0, 60, 361), flat(3.0, 60, 361)
    long_c, long_p = flat(0.5, 60, 361), flat(0.5, 60, 361)
    legs = [(short_c, -1), (short_p, -1), (long_c, 1), (long_p, 1)]
    t = r.spread_trade(legs, 60, 5.0, 0.0, 0.0, 0.0)
    # credit 5.0 = the width: no risk -> skipped
    assert t is None
    legs[0] = (flat(2.0, 60, 361), -1)
    t = r.spread_trade(legs, 60, 5.0, 0.0, 0.0, 0.0)
    assert t.basis == pytest.approx(1.0)                 # risk = 5 - 4 credit
    assert t.pnl == pytest.approx(0.0) and t.exit_reason == "time_cutoff"


def test_spread_fills_charge_h_on_every_leg_and_fees_per_leg():
    legs = [(flat(2.0, 60, 361), -1), (flat(0.5, 60, 361), 1)]
    t = r.spread_trade(legs, 60, 5.0, 0.01, 0.01, 2.10)
    credit = (2.0 - 0.01) - (0.5 + 0.01)
    close = (2.0 + 0.01) - (0.5 - 0.01)
    assert t.basis == pytest.approx(5.0 - credit)
    assert t.pnl == pytest.approx((credit - close) * 100 - 4.20)
    assert t.fees == pytest.approx(4.20)


def test_managed_exit_takes_half_the_credit_or_cuts_at_the_credit():
    short = {**flat(2.0, 60, 120), **flat(1.2, 120, 391)}
    legs = [(short, -1), (flat(0.4, 60, 391), 1)]       # credit 1.6
    t = r.spread_trade(legs, 60, 5.0, 0.0, 0.0, 0.0, managed=True)
    assert t.exit_reason == "profit_target" and t.exit_minute == 120
    short = {**flat(2.0, 60, 150), **flat(3.6, 150, 391)}
    legs = [(short, -1), (flat(0.4, 60, 391), 1)]
    t = r.spread_trade(legs, 60, 5.0, 0.0, 0.0, 0.0, managed=True)
    assert t.exit_reason == "stop_loss" and t.pnl == pytest.approx(-160.0)
    # held: the same move rides to 15:30
    assert r.spread_trade(legs, 60, 5.0, 0.0, 0.0, 0.0).exit_reason == "time_cutoff"


def test_managed_exits_wait_for_every_leg_to_be_fresh():
    short = {**flat(2.0, 60, 61), 200: 1.0, 360: 1.0}
    legs = [(short, -1), (flat(0.4, 60, 391), 1)]
    t = r.spread_trade(legs, 60, 5.0, 0.0, 0.0, 0.0, managed=True)
    assert t.exit_minute == 200                            # not before the short leg prints again


# --- one ticker-day ------------------------------------------------------------------

def _day(spot1000=500.0, spot1030=500.0):
    legs = {}
    for side, strike in r.contracts_needed(spot1000, spot1030):
        distance = abs(strike - spot1030)
        legs[(side, strike)] = flat(2.0 if distance < 1 else 1.0 if distance <= 3 else 0.3, 30, 391)
    return legs


def test_usable_needs_the_atm_pair_at_both_times():
    legs = _day()
    assert r.usable(legs, 500.0, 500.0)
    legs[("put", 500.0)] = flat(2.0, 50, 391)               # nothing at 10:00
    assert not r.usable(legs, 500.0, 500.0)


def test_replay_day_produces_every_trade_and_c4_follows_trail30():
    out = r.replay_day(_day(), 500.0, 500.0, {"trail30": 0.4}, H, 2.10)
    assert out[("atm", 30, "call", "E0")] is not None
    assert all(out[("atm", 60, s, n)] is not None for s in ("call", "put") for n in r.EXIT_SETS)
    assert all(out[("sell", t)] is not None for t in r.SELL_TESTS)
    assert out[("sell_coin",)] is not None
    aside = r.replay_day(_day(), 500.0, 500.0, {"trail30": 0.0}, H, 2.10)
    assert aside[("sell", r.SELL_TESTS[3])] is None


def test_direction_rows_net_and_excess_over_the_coin():
    call = r.Trade(10.0, 0, "x", 0)
    put = r.Trade(-20.0, 0, "x", 0)
    day = {("atm", 60, "call", "E0"): call, ("atm", 60, "put", "E0"): put,
           ("atm", 30, "call", "E0"): call, ("atm", 30, "put", "E0"): put}
    rows = r.direction_rows(day, {"trail30": 0.5, "orb15": -0.2, "gap_behaviour": None})
    assert rows["trail30@10:30"] == (10.0, 15.0)
    assert rows["orb15@10:00"] == (-20.0, -15.0)
    assert "gap_behaviour@10:00" not in rows


# --- verdicts ------------------------------------------------------------------------

def _days(values_by_year: dict) -> dict:
    out = {}
    for year, values in values_by_year.items():
        for i, v in enumerate(values):
            out[date(year, 1 + i // 28, 1 + i % 28)] = v
    return out


def test_direction_verdict_needs_t_every_year_and_net():
    ex = _days({y: [3.0, 1.0] * 50 for y in r.YEARS})
    assert r.direction_verdict(ex, _days({y: [1.0] * 100 for y in r.YEARS}))["verdict"] == "PASS"
    assert r.direction_verdict(ex, _days({y: [-1.0] * 100 for y in r.YEARS}))["verdict"] == "INCONCLUSIVE"
    mixed = _days({2024: [3.0, 1.0] * 50, 2025: [3.0, 1.0] * 50, 2026: [-1.0, -2.0] * 5})
    assert r.direction_verdict(mixed, mixed)["verdict"] == "INCONCLUSIVE"
    noise = _days({y: [1.0, -1.0] * 50 for y in r.YEARS})
    assert r.direction_verdict(noise, noise)["verdict"] == "FAIL"


def test_exit_and_selling_verdicts():
    better = _days({y: [2.0, 0.5] * 50 for y in r.YEARS})
    assert r.exit_verdict(better)["verdict"] == "BETTER"
    assert r.exit_verdict({d: -v for d, v in better.items()})["verdict"] == "WORSE"
    s = r.selling_verdict(better, {d: -25.0 if i == 0 else 10.0 for i, d in enumerate(sorted(better))})
    assert s["verdict"] == "PASS"
    assert s["worst_day"] == 0.5
    assert s["max_drawdown"] == pytest.approx(-25.0)


def test_coverage_drops_thin_years_and_stops_below_the_minimum():
    complete = {"SPY": {date(2024, 3, d) for d in range(1, 21)} | {date(2025, 3, d) for d in range(1, 21)}}
    usable = {"SPY": {date(2024, 3, d) for d in range(1, 21)} | {date(2025, 3, d) for d in range(1, 10)}}
    cov = r.coverage(usable, complete)
    assert cov["dropped"] == [("SPY", 2025)]
    assert cov["days"] == 20 and not cov["enough"]
    assert cov["lost"][("SPY", 2025)] == (11, 20)
