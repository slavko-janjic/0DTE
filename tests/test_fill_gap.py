"""analytics.fill_gap: the lab's paper fills against real option trades."""
import math
from datetime import date

import pytest

from analytics import fill_gap
from analytics.fill_gap import Fill, QuoteRow
from data import market_data

DAY = date(2026, 11, 2)


def test_minute_of_converts_to_market_minutes():
    # 15:01:30 UTC in November is 10:01:30 ET
    day, minute = fill_gap.minute_of("2026-11-02T15:01:30+00:00")
    assert day == DAY and minute == pytest.approx(31.5)


def test_buckets_start_at_0945():
    assert fill_gap.bucket(14.9) is None
    assert fill_gap.bucket(15) == 0
    assert fill_gap.bucket(30) == 1
    assert fill_gap.bucket_label(0) == "09:45"
    assert fill_gap.bucket_label(24) == "15:45"


def test_attach_spot_then_takes_the_nearest_row_within_tolerance():
    rows = [QuoteRow("SPY", DAY, m, 600.0, 600.0 + m, 1.0) for m in (10.0, 14.0, 26.0, 29.5, 60.0)]
    fill_gap.attach_spot_then(rows)
    by_minute = {r.minute: r.spot_then for r in rows}
    assert by_minute[29.5] == 614.0     # 14.5 wanted: 14.0 is nearest
    assert by_minute[26.0] == 610.0     # 11.0 wanted: 10.0 is within 2 minutes
    assert by_minute[60.0] is None      # 45 wanted: nothing within 2 minutes
    assert by_minute[10.0] is None


def test_attach_spot_then_keeps_ticker_days_apart():
    rows = [QuoteRow("SPY", DAY, 15.0, 600.0, 600.0, 1.0),
            QuoteRow("QQQ", DAY, 30.0, 500.0, 500.0, 1.0)]
    fill_gap.attach_spot_then(rows)
    assert rows[1].spot_then is None


def test_lab_mid_replays_the_live_correction():
    """Same inputs, same answer as market_data.correct_quote_delay's shift."""
    row = QuoteRow("SPY", DAY, 60.0, 600.0, 601.0, 1.50, spot_then=599.5)
    years_now = (390 - 60) / fill_gap.YEAR_MINUTES
    years_then = years_now + 15 / fill_gap.YEAR_MINUTES
    sigma = market_data.implied_vol(1.50, 599.5, 600.0, years_then, "call")
    expected = market_data.bs_price(601.0, 600.0, sigma, years_now, "call")
    assert fill_gap.lab_mid(row) == pytest.approx(expected)
    assert fill_gap.lab_mid(row) > 1.50         # the share rose: the call is worth more


def test_lab_mid_needs_the_old_share_price():
    assert fill_gap.lab_mid(QuoteRow("SPY", DAY, 60.0, 600.0, 601.0, 1.5)) is None


def test_delay_shift_falls_back_to_intrinsic():
    # a mid below intrinsic can't be inverted: the shift is the intrinsic change
    shift = market_data.delay_shift(4.0, 605.0, 607.0, 600.0, 1e-4, 9e-5, "call")
    assert shift == pytest.approx(2.0)


def test_contracts_needed_covers_quotes_and_fills():
    rows = [QuoteRow("SPY", DAY, 30.0, 600.0, 600.0, 1.0)]
    fills = [Fill("x", "SPY", DAY, "put", 598.0, 31, 60, 1.0, 1.1, "stop_loss"),
             Fill("x", "QQQ", DAY, "call", 500.0, 31, 60, 1.0, 1.1, "stop_loss")]
    assert fill_gap.contracts_needed(rows, fills) == {
        ("SPY", DAY): {("call", 600.0), ("put", 598.0)}, ("QQQ", DAY): {("call", 500.0)}}


def _bars(path: dict, side="call", strike=600.0, ticker="SPY"):
    return {(ticker, DAY): {(side, strike): path}}


def test_quote_gaps_measures_c0_raw_and_the_lagged_raw():
    row = QuoteRow("SPY", DAY, 45.2, 600.0, 600.0, 2.0, spot_then=600.0)
    bars = _bars({45: 2.0, 30: 2.0})
    [gap] = fill_gap.quote_gaps([row], bars)
    assert gap["bucket"] == 2
    assert gap["raw_now"] == pytest.approx(0.0)
    assert gap["raw_lag"] == pytest.approx(0.0)
    assert gap["c0"] < 0     # unchanged share price: the correction only takes theta off


def test_quote_gaps_skips_rows_without_a_real_bar_or_before_0945():
    rows = [QuoteRow("SPY", DAY, 45.0, 600.0, 600.0, 2.0, spot_then=600.0),
            QuoteRow("SPY", DAY, 10.0, 600.0, 600.0, 2.0, spot_then=600.0)]
    assert fill_gap.quote_gaps(rows, _bars({10: 2.0})) == []


def test_fill_gaps_entry_exit_and_trade_gap():
    fill = Fill("s", "SPY", DAY, "put", 600.0, 31.4, 50.9, 2.2, 1.3, "stop_loss")
    [gap], missing = fill_gap.fill_gaps([fill], _bars({31: 2.0, 50: 1.5}, side="put"))
    assert missing == 0
    assert gap["entry"] == pytest.approx(10.0)               # paid 2.20 for a 2.00 option
    assert gap["exit"] == pytest.approx((1.3 / 1.5 - 1) * 100)
    lab, real = 1.3 / 2.2 - 1, 1.5 / 2.0 - 1
    assert gap["trade"] == pytest.approx((lab - real) * 100)
    assert gap["real_return"] == pytest.approx(-25.0)


def test_fill_gaps_counts_unmatched_fills():
    fill = Fill("s", "SPY", DAY, "call", 600.0, 31, 50, 2.0, 1.0, "stop_loss")
    assert fill_gap.fill_gaps([fill], _bars({31: 2.0})) == ([], 1)


def test_day_bootstrap_is_deterministic_and_brackets_the_mean():
    by_day = {date(2026, 11, d): [float(d), float(d) + 1] for d in range(2, 22)}
    low, high = fill_gap.day_bootstrap_ci(by_day)
    assert (low, high) == fill_gap.day_bootstrap_ci(by_day)
    mean = sum(sum(v) for v in by_day.values()) / 40
    assert low < mean < high


def test_report_lines_render_without_fills():
    row = QuoteRow("SPY", DAY, 45.2, 600.0, 600.0, 2.0, spot_then=600.0)
    lines = fill_gap.report_lines(fill_gap.quote_gaps([row], _bars({45: 2.0, 30: 2.0})), [], 3)
    text = "\n".join(lines)
    assert "| 10:15 | 1 |" in text and "No closed lab fills" in text


def test_report_lines_with_fills():
    fills = [Fill("s", "SPY", date(2026, 11, d), "call", 600.0, 31, 50, 2.2, 1.3, "stop_loss")
             for d in (2, 3)]
    bars = {("SPY", date(2026, 11, d)): {("call", 600.0): {31: 2.0, 50: 1.5}} for d in (2, 3)}
    fg, missing = fill_gap.fill_gaps(fills, bars)
    text = "\n".join(fill_gap.report_lines([], fg, missing))
    assert "2 matched on 2 days" in text
    assert "| exit: stop_loss | 2 |" in text
    assert not math.isnan(fg[0]["trade"])


def test_research_bar_cache_fetches_only_days_missing_a_contract(tmp_path, monkeypatch):
    import research
    calls = []

    def fake_fetch(ticker, day, contracts, keys):
        calls.append((ticker, day, set(contracts)))
        return [(side, strike, 31, 1.0, 5) for side, strike in sorted(contracts)]

    monkeypatch.setattr(research.option_history, "fetch_day", fake_fetch)
    needs = {("SPY", DAY): {("call", 600.0)}}
    bars = research._fill_gap_bars(tmp_path, needs, ("k", "s"), fetch=True)
    assert bars[("SPY", DAY)][("call", 600.0)] == {31: 1.0}
    research._fill_gap_bars(tmp_path, needs, ("k", "s"), fetch=True)
    assert len(calls) == 1                        # cached: no second fetch
    needs[("SPY", DAY)].add(("put", 598.0))
    bars = research._fill_gap_bars(tmp_path, needs, ("k", "s"), fetch=True)
    assert calls[-1][2] == {("call", 600.0), ("put", 598.0)}
    assert set(bars[("SPY", DAY)]) == {("call", 600.0), ("put", 598.0)}
    assert research._fill_gap_bars(tmp_path, {("QQQ", DAY): {("call", 1.0)}}, None,
                                   fetch=False) == {}


# --- held contracts: the raw quote read 15 minutes back (C3, addendum B) -------

from analytics.fill_gap import HeldQuote  # noqa: E402


def test_moneyness_by_side():
    assert fill_gap.moneyness("call", 600.0, 600.3) == "ATM"
    assert fill_gap.moneyness("call", 598.0, 600.3) == "ITM"
    assert fill_gap.moneyness("put", 598.0, 600.3) == "OTM"
    assert fill_gap.moneyness("put", 603.0, 600.3) == "ITM"
    assert fill_gap.moneyness("put", 603.0, None) is None


def test_contracts_needed_adds_held_contracts():
    held = [HeldQuote("SPY", DAY, 60.0, "put", 597.0, 600.0, 1.0, 1.1)]
    assert fill_gap.contracts_needed([], [], held) == {("SPY", DAY): {("put", 597.0)}}


def test_held_gaps_read_the_raw_quote_at_the_time_it_reflects():
    # the raw mid (1.50) is exactly the real price 15 minutes back; the lab's
    # corrected mid (2.20) is 10% over the real price now (2.00)
    q = HeldQuote("SPY", DAY, 60.4, "put", 602.0, 600.0, 1.50, 2.20)
    [gap] = fill_gap.held_gaps([q], _bars({60: 2.0, 45: 1.5}, side="put", strike=602.0))
    assert gap["raw_lag"] == pytest.approx(0.0)
    assert gap["lab"] == pytest.approx(10.0)
    assert gap["raw_now"] == pytest.approx(-25.0)
    assert (gap["side"], gap["moneyness"], gap["bucket"]) == ("put", "ITM", 3)


def test_held_gaps_need_both_real_bars_and_skip_the_open():
    quotes = [HeldQuote("SPY", DAY, 60.0, "call", 600.0, 600.0, 1.5, 2.0),      # no bar at 45
              HeldQuote("SPY", DAY, 10.0, "call", 600.0, 600.0, 1.5, 2.0)]      # before 09:45
    assert fill_gap.held_gaps(quotes, _bars({60: 2.0, 10: 2.0})) == []
    [gap] = fill_gap.held_gaps([HeldQuote("SPY", DAY, 60.0, "call", 600.0, 600.0, 1.5, None)],
                               _bars({60: 2.0, 45: 1.5}))
    assert gap["lab"] is None


def _held_rows(n_days, raw_lag, lab, side="call", moneyness="ATM", per_day=80):
    return [{"day": date(2026, 12, 1) + __import__("datetime").timedelta(days=d), "minute": 60.0,
             "bucket": 3, "side": side, "moneyness": moneyness,
             "raw_lag": raw_lag(i), "lab": lab(i), "raw_now": 0.0, "ticker": "SPY"}
            for d in range(n_days) for i in range(per_day)]


def test_c3_verdict_needs_enough_days_and_rows():
    verdict, reasons = fill_gap.c3_verdict(_held_rows(5, lambda i: 0.0, lambda i: 0.0))
    assert verdict == "TOO FEW" and "5 days" in reasons[0]


def test_c3_verdict_passes_a_tight_raw_quote_and_fails_a_loose_one():
    tight = _held_rows(16, lambda i: (i % 5) - 2.0, lambda i: (i % 21) - 10.0)
    assert fill_gap.c3_verdict(tight)[0] == "PASS"
    loose = _held_rows(16, lambda i: (i % 21) - 10.0, lambda i: (i % 21) - 10.0)
    verdict, reasons = fill_gap.c3_verdict(loose)
    assert verdict == "FAIL"
    assert any("width" in r and "FAIL" in r for r in reasons)


def test_c3_verdict_holds_puts_and_itm_to_their_own_limit():
    rows = (_held_rows(16, lambda i: (i % 3) - 1.0, lambda i: (i % 21) - 10.0)
            + _held_rows(16, lambda i: 7.0, lambda i: (i % 21) - 10.0, side="put",
                         moneyness="ITM", per_day=10))
    verdict, reasons = fill_gap.c3_verdict(rows)
    assert verdict == "FAIL"
    assert any("puts" in r and "FAIL" in r for r in reasons)
    assert any("ITM" in r and "FAIL" in r for r in reasons)


def test_held_report_lines_empty_and_with_rows():
    assert "log_held_quotes" in "\n".join(fill_gap.held_report_lines([]))
    q = HeldQuote("SPY", DAY, 60.4, "put", 602.0, 600.0, 1.50, 2.20)
    hg = fill_gap.held_gaps([q], _bars({60: 2.0, 45: 1.5}, side="put", strike=602.0))
    text = "\n".join(fill_gap.held_report_lines(hg))
    assert "| put | 1 |" in text and "| ITM | 1 |" in text
    assert "**TOO FEW**" in text


def test_research_reads_held_quotes_0dte_only_and_survives_an_old_db(tmp_path):
    import sqlite3
    import research
    from storage import db as storage

    old = tmp_path / "old.db"
    sqlite3.connect(old).close()
    with research._connect_ro(str(old)) as con:
        assert research._held_quote_inputs(con, DAY, DAY) == []

    db_path = str(tmp_path / "new.db")
    storage.init_db(db_path)
    base = {"strike": 600.0, "spot": 600.2, "raw_bid": 1.0, "raw_ask": 1.2, "bid": 1.4, "ask": 1.6}
    ts = "2026-11-02T15:30:00+00:00"     # 10:30 ET
    storage.insert_held_quote_snapshots(db_path, "SPY", [
        {**base, "option_type": "call", "expiration": "2026-11-02"},
        {**base, "option_type": "put", "expiration": "2026-11-03"},          # not 0DTE
        {**base, "option_type": "call", "expiration": "2026-11-02", "strike": 601.0,
         "raw_bid": None},                                                   # no raw quote
    ], timestamp=ts)
    storage.insert_held_quote_snapshots(db_path, "IWM", [
        {**base, "option_type": "call", "expiration": "2026-11-02"}], timestamp=ts)
    with research._connect_ro(db_path) as con:
        [q] = research._held_quote_inputs(con, DAY, DAY)
    assert (q.ticker, q.side, q.strike, q.minute) == ("SPY", "call", 600.0, 60.0)
    assert q.raw_mid == pytest.approx(1.1) and q.lab_mid == pytest.approx(1.5)
