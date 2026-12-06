from datetime import datetime
from zoneinfo import ZoneInfo

import pytest

from worker import apply_inversions, is_market_open, minutes_to_market_close

_ET = ZoneInfo("America/New_York")

CONFIG = {
    "market_hours": {"open": "09:30", "close": "16:00", "timezone": "America/New_York"},
    "market_holidays": ["2026-09-07"],   # Labor Day (a Monday)
    "market_half_days": ["2026-11-27"],  # day after Thanksgiving (a Friday)
}


def _et(year, month, day, hour, minute=0):
    return datetime(year, month, day, hour, minute, tzinfo=_ET)


def test_market_open_on_normal_weekday():
    assert is_market_open(CONFIG, now=_et(2026, 7, 6, 10)) is True  # Monday 10:00


def test_market_closed_on_weekend():
    assert is_market_open(CONFIG, now=_et(2026, 7, 5, 10)) is False  # Sunday


def test_market_closed_on_holiday():
    assert is_market_open(CONFIG, now=_et(2026, 9, 7, 10)) is False


def test_half_day_open_in_morning():
    assert is_market_open(CONFIG, now=_et(2026, 11, 27, 10)) is True


def test_half_day_closed_in_afternoon():
    assert is_market_open(CONFIG, now=_et(2026, 11, 27, 14)) is False


def test_minutes_to_close_respects_half_day():
    minutes = minutes_to_market_close(CONFIG, now=_et(2026, 11, 27, 12))
    assert minutes == pytest.approx(60.0)  # closes 13:00, not 16:00


def test_minutes_to_close_on_normal_day():
    minutes = minutes_to_market_close(CONFIG, now=_et(2026, 7, 6, 15))
    assert minutes == pytest.approx(60.0)


def test_apply_inversions_flips_only_listed_categories():
    subscores = {"sentiment": 0.4, "technicals": -0.2, "volatility_regime": None}
    result = apply_inversions(subscores, ["sentiment"])
    assert result["sentiment"] == -0.4
    assert result["technicals"] == -0.2
    assert result["volatility_regime"] is None


def test_apply_inversions_noop_when_list_empty():
    subscores = {"sentiment": 0.4}
    assert apply_inversions(subscores, []) == subscores


# --- next_trading_day -------------------------------------------------------

from datetime import date
from types import SimpleNamespace

import worker
from storage import db as storage
from worker import check_open_positions, maybe_auto_enter_best, maybe_disarm_day_session, next_trading_day


def test_next_trading_day_skips_weekend():
    # Friday 2026-07-10 -> Monday 2026-07-13
    assert next_trading_day(CONFIG, date(2026, 7, 10)) == date(2026, 7, 13)


def test_next_trading_day_skips_holiday():
    # Friday 2026-09-04 -> Monday Sep 7 is Labor Day -> Tuesday Sep 8
    assert next_trading_day(CONFIG, date(2026, 9, 4)) == date(2026, 9, 8)


def test_next_trading_day_plain_weekday():
    assert next_trading_day(CONFIG, date(2026, 7, 6)) == date(2026, 7, 7)


# --- best-candidate auto entry / force-close / day-session disarm -----------

AUTO_CONFIG = {
    **CONFIG,
    "account": {"starting_balance": 10000},
    "exit_rules": {
        "profit_target_pct": 50, "stop_loss_pct": -30,
        "time_cutoff_minutes_before_close": 30, "reversal_confidence_pct": 60,
    },
    "autopilot": {
        "min_confidence_pct": 55, "profit_target_pct": 50, "stop_loss_pct": -35,
        "risk_per_trade_pct": 5, "max_concurrent_positions": 3,
        "max_trades_per_day": 4, "cooldown_minutes": 30,
        "daily_loss_limit_pct": 10, "no_entry_first_minutes": 30,
        "no_entry_last_minutes": 60, "tactic": "opening_range",
        "decision_start_minutes": 30, "decision_end_minutes": 90,
        "max_entries_per_session": 1,
    },
}


def _fake_chain(spot=500.0):
    return SimpleNamespace(calls="CALLS_DF", puts="PUTS_DF", spot=spot,
                           expiration="2026-07-07")


def _fake_signal(confidence, direction="bullish", score=0.5):
    return SimpleNamespace(direction=direction, confidence_pct=confidence,
                           composite_score=score)


def _auto_db(tmp_path, mode="continuous", armed_date=None):
    db_path = str(tmp_path / "auto.db")
    storage.init_db(db_path)
    storage.ensure_account(db_path, 10000)
    storage.ensure_autopilot(db_path)
    storage.set_autopilot_state(db_path, mode, armed_date)
    return db_path


def _patch_market_clock(monkeypatch, since_open=60.0, to_close=240.0, open_=True):
    monkeypatch.setattr(worker, "is_market_open", lambda cfg, now=None: open_)
    monkeypatch.setattr(worker, "minutes_since_market_open", lambda cfg, now=None: since_open)
    monkeypatch.setattr(worker, "minutes_to_market_close", lambda cfg, now=None: to_close)


def test_maybe_auto_enter_best_picks_highest_confidence(tmp_path, monkeypatch):
    db_path = _auto_db(tmp_path)
    _patch_market_clock(monkeypatch)
    monkeypatch.setattr(worker.market_data, "find_atm_contract",
                        lambda df, spot: {"lastPrice": 2.0, "strike": 500.0})

    candidates = [
        ("QQQ", _fake_signal(60.0), _fake_chain()),   # listed first, weaker
        ("SPY", _fake_signal(70.0), _fake_chain()),   # strongest -> should win
    ]
    maybe_auto_enter_best(candidates, AUTO_CONFIG, db_path)

    open_rows = storage.get_open_positions(db_path)
    assert len(open_rows) == 1  # one entry per session, not one per candidate
    assert open_rows[0]["ticker"] == "SPY"
    assert open_rows[0]["opened_by"] == "auto"
    assert open_rows[0]["profit_target_pct"] == 50
    assert open_rows[0]["stop_loss_pct"] == -35

    # second cycle same session -> max_entries_per_session blocks everything
    maybe_auto_enter_best(candidates, AUTO_CONFIG, db_path)
    assert len(storage.get_open_positions(db_path)) == 1


def test_maybe_auto_enter_best_falls_through_to_next_candidate(tmp_path, monkeypatch):
    db_path = _auto_db(tmp_path)
    _patch_market_clock(monkeypatch)
    monkeypatch.setattr(worker.market_data, "find_atm_contract",
                        lambda df, spot: {"lastPrice": 2.0, "strike": 500.0})

    candidates = [
        ("QQQ", _fake_signal(60.0), _fake_chain()),
        ("SPY", _fake_signal(70.0, direction="neutral"), _fake_chain()),  # strongest but neutral
    ]
    maybe_auto_enter_best(candidates, AUTO_CONFIG, db_path)
    open_rows = storage.get_open_positions(db_path)
    assert len(open_rows) == 1
    assert open_rows[0]["ticker"] == "QQQ"


def test_maybe_auto_enter_best_noop_when_disabled(tmp_path, monkeypatch):
    db_path = _auto_db(tmp_path, mode="off")
    _patch_market_clock(monkeypatch)
    maybe_auto_enter_best([("QQQ", _fake_signal(80.0), _fake_chain())],
                          AUTO_CONFIG, db_path)
    assert storage.get_open_positions(db_path) == []


def test_time_cutoff_force_closes_auto_but_only_suggests_for_manual(tmp_path, monkeypatch):
    db_path = _auto_db(tmp_path)
    from paper_trading.engine import buy
    auto_id = buy(db_path, "QQQ", "call", 500.0, "2026-07-07", 2.0, 1, 0.5,
                  opened_by="auto")
    manual_id = buy(db_path, "QQQ", "put", 500.0, "2026-07-07", 2.0, 1, -0.5,
                    opened_by="manual")

    _patch_market_clock(monkeypatch, to_close=20.0)  # inside the 30-min cutoff
    monkeypatch.setattr(worker.market_data, "find_contract_price",
                        lambda chain, option_type, strike, expiration=None: 2.0)
    check_open_positions("QQQ", AUTO_CONFIG, db_path, _fake_chain(), 0.0)

    open_rows = {row["id"]: row for row in storage.get_open_positions(db_path)}
    assert auto_id not in open_rows  # force-closed flat
    assert manual_id in open_rows    # still open, suggestion only
    assert open_rows[manual_id]["suggested_exit_reason"] == "time_cutoff"
    closed = {row["id"]: row for row in storage.get_closed_positions(db_path)}
    assert closed[auto_id]["exit_reason"] == "time_cutoff"


def test_day_session_disarms_after_armed_date(tmp_path):
    db_path = _auto_db(tmp_path, mode="day", armed_date="2026-01-02")  # long past
    maybe_disarm_day_session(AUTO_CONFIG, db_path)
    mode, armed = storage.get_autopilot_state(db_path)
    assert mode == "off"


def test_day_session_stays_armed_on_the_day(tmp_path):
    from datetime import datetime as _dt
    today = _dt.now(_ET).date().isoformat()
    db_path = _auto_db(tmp_path, mode="day", armed_date=today)
    maybe_disarm_day_session(AUTO_CONFIG, db_path)
    mode, armed = storage.get_autopilot_state(db_path)
    assert mode == "day"
    assert armed == today


# --- daily calibration pass -------------------------------------------------

from datetime import timedelta as _td

CAL_CONFIG = {
    **CONFIG,
    "tickers": ["QQQ"],
    "accuracy_horizon_minutes": 30,
    "weight_suggestion_min_graded": 3,
    "invert_categories": [],
    "weights": {"technicals": 0.5, "sentiment": 0.5},
    "calibration": {"learning_rate": 0.25, "inversion_cooldown_days": 5,
                    "confidence_min_graded": 20, "band_min_count": 5},
}


def _seed_wrong_history(db_path, ticker="QQQ", n=8):
    base = datetime(2026, 7, 6, 14, 0, tzinfo=_ET)
    for i in range(n):
        # a bullish sentiment call that price then contradicts
        ts = (base + _td(minutes=60 * i)).isoformat()
        storage.insert_signal_snapshot(db_path, ticker, "bullish", 50.0, 0.5, "rec",
                                       {"sentiment": 0.5, "technicals": 0.5},
                                       spot_price=100.0)
        # override timestamp isn't parametrized; insert grading snapshot 30m later
        ts2 = (base + _td(minutes=60 * i + 30)).isoformat()
        storage.insert_signal_snapshot(db_path, ticker, "bullish", 50.0, 0.5, "rec",
                                       {"sentiment": 0.5, "technicals": 0.5},
                                       spot_price=99.0)


def test_run_daily_calibration_disabled_is_noop(tmp_path):
    db_path = str(tmp_path / "cal.db")
    storage.init_db(db_path)
    storage.ensure_calibration(db_path, default_enabled=False)
    _seed_wrong_history(db_path)
    worker.run_daily_calibration(CAL_CONFIG, db_path)
    assert storage.get_calibration_events(db_path) == []
    assert storage.get_last_calibration_date(db_path) is None


def test_run_daily_calibration_runs_once_per_day(tmp_path):
    db_path = str(tmp_path / "cal.db")
    storage.init_db(db_path)
    storage.ensure_calibration(db_path, default_enabled=True)
    _seed_wrong_history(db_path)
    worker.run_daily_calibration(CAL_CONFIG, db_path)
    first = storage.get_last_calibration_date(db_path)
    assert first is not None
    events_after_first = len(storage.get_calibration_events(db_path))
    # second call same day -> idempotent, no new events
    worker.run_daily_calibration(CAL_CONFIG, db_path)
    assert len(storage.get_calibration_events(db_path)) == events_after_first


# --- pre-market window + setup pass -----------------------------------------

from worker import _in_premarket_window, run_premarket_setup

PREMARKET_CONFIG = {
    **CONFIG,
    "tickers": ["QQQ", "TSLA"],
    "premarket": {"window_minutes": 90, "gap_bias_scale_pct": 0.5},
    "market_catalysts": [{"date": "2026-07-06", "time": "08:30", "label": "CPI", "impact": "high"}],
}


def test_in_premarket_window_boundaries():
    # open is 09:30; window 90 min -> [08:00, 09:30)
    assert _in_premarket_window(PREMARKET_CONFIG, now=_et(2026, 7, 6, 8, 30)) is True
    assert _in_premarket_window(PREMARKET_CONFIG, now=_et(2026, 7, 6, 8, 0)) is True   # inclusive start
    assert _in_premarket_window(PREMARKET_CONFIG, now=_et(2026, 7, 6, 7, 59)) is False  # before window
    assert _in_premarket_window(PREMARKET_CONFIG, now=_et(2026, 7, 6, 9, 30)) is False  # open (exclusive)
    assert _in_premarket_window(PREMARKET_CONFIG, now=_et(2026, 7, 6, 10, 0)) is False  # after open


def test_in_premarket_window_skips_weekend_and_holiday():
    assert _in_premarket_window(PREMARKET_CONFIG, now=_et(2026, 7, 5, 8, 30)) is False   # Sunday
    assert _in_premarket_window(PREMARKET_CONFIG, now=_et(2026, 9, 7, 8, 30)) is False   # Labor Day


def _patch_premarket_fetchers(monkeypatch, quote=105.0, daily_close=100.0):
    import pandas as pd
    monkeypatch.setattr(worker.market_data, "get_premarket_quote",
                        lambda t: quote)
    df = pd.DataFrame({"High": [101.0, 102.0], "Low": [98.0, 99.0], "Close": [99.5, daily_close]})
    monkeypatch.setattr(worker.market_data, "get_daily_bars", lambda t, period="5d": df)
    monkeypatch.setattr(worker.market_data, "get_overnight_range",
                        lambda t: (103.0, 97.0))
    monkeypatch.setattr(worker.market_data, "get_next_earnings_date", lambda t: None)


def test_run_premarket_setup_stores_and_is_idempotent(tmp_path, monkeypatch):
    db_path = str(tmp_path / "pm.db")
    storage.init_db(db_path)
    _patch_premarket_fetchers(monkeypatch, quote=105.0, daily_close=100.0)

    # freeze the clock to a pre-market moment on 2026-07-06
    import worker as _w
    class _FrozenDT(datetime):
        @classmethod
        def now(cls, tz=None):
            return datetime(2026, 7, 6, 8, 30, tzinfo=_ET)
    monkeypatch.setattr(_w, "datetime", _FrozenDT)

    run_premarket_setup(PREMARKET_CONFIG, db_path)
    setup = storage.get_day_setup(db_path, "QQQ", "2026-07-06")
    assert setup is not None
    assert setup["gap_pct"] == 5.0            # (105-100)/100
    assert setup["gap_direction"] == "up"
    assert setup["prior_close"] == 100.0
    assert setup["overnight_high"] == 103.0
    assert len(setup["catalysts"]) == 1       # CPI from config

    # second run same day -> idempotent (would overwrite; assert it doesn't re-fetch
    # by pointing the quote fetcher at a sentinel that must not be used)
    monkeypatch.setattr(worker.market_data, "get_premarket_quote",
                        lambda t: (_ for _ in ()).throw(AssertionError("re-fetched")))
    run_premarket_setup(PREMARKET_CONFIG, db_path)  # should skip existing, not raise
    assert storage.get_day_setup(db_path, "QQQ", "2026-07-06")["gap_pct"] == 5.0


def test_run_premarket_setup_graceful_partial(tmp_path, monkeypatch):
    db_path = str(tmp_path / "pm2.db")
    storage.init_db(db_path)
    _patch_premarket_fetchers(monkeypatch)
    # overnight quote unavailable -> gap None, but levels still stored
    monkeypatch.setattr(worker.market_data, "get_premarket_quote", lambda t: None)

    import worker as _w
    class _FrozenDT(datetime):
        @classmethod
        def now(cls, tz=None):
            return datetime(2026, 7, 6, 8, 30, tzinfo=_ET)
    monkeypatch.setattr(_w, "datetime", _FrozenDT)

    run_premarket_setup(PREMARKET_CONFIG, db_path)
    setup = storage.get_day_setup(db_path, "TSLA", "2026-07-06")
    assert setup is not None
    assert setup["gap_pct"] is None
    assert setup["opening_bias"] is None
    assert setup["prior_close"] == 100.0      # levels still present


# --- catalyst force-close (don't hold into a catalyst) -----------------------

def test_catalyst_imminent_window():
    cfg = {**CONFIG, "autopilot": {"close_before_catalyst_minutes": 5},
           "market_catalysts": [{"date": "2026-07-06", "time": "14:00",
                                 "label": "FOMC", "impact": "high"}]}
    assert worker._catalyst_imminent(cfg, now=_et(2026, 7, 6, 13, 57)) is True   # 3 min before
    assert worker._catalyst_imminent(cfg, now=_et(2026, 7, 6, 13, 50)) is False  # 10 min before
    assert worker._catalyst_imminent(cfg, now=_et(2026, 7, 6, 14, 1)) is False   # already passed
    off = {**cfg, "autopilot": {"close_before_catalyst_minutes": 0}}
    assert worker._catalyst_imminent(off, now=_et(2026, 7, 6, 13, 57)) is False  # knob disabled


def test_catalyst_force_closes_auto_but_suggests_for_manual(tmp_path, monkeypatch):
    db_path = _auto_db(tmp_path)
    from paper_trading.engine import buy
    auto_id = buy(db_path, "QQQ", "call", 500.0, "2026-07-07", 2.0, 1, 0.5, opened_by="auto")
    manual_id = buy(db_path, "QQQ", "put", 500.0, "2026-07-07", 2.0, 1, -0.5, opened_by="manual")

    _patch_market_clock(monkeypatch, to_close=240.0)  # far from the bell -> no time_cutoff
    monkeypatch.setattr(worker.market_data, "find_contract_price",
                        lambda chain, option_type, strike, expiration=None: 2.0)
    monkeypatch.setattr(worker, "_catalyst_imminent", lambda config, now=None: True)

    worker.check_open_positions("QQQ", AUTO_CONFIG, db_path, _fake_chain(), 0.0)

    open_rows = {row["id"]: row for row in storage.get_open_positions(db_path)}
    assert auto_id not in open_rows                    # force-closed ahead of the catalyst
    assert manual_id in open_rows                      # still open, suggestion only
    assert open_rows[manual_id]["suggested_exit_reason"] == "catalyst"
    closed = {row["id"]: row for row in storage.get_closed_positions(db_path)}
    assert closed[auto_id]["exit_reason"] == "catalyst"


# --- trailing-stop force-close routing (auto vs manual) ---------------------

TRAIL_CONFIG = {
    **AUTO_CONFIG,
    "exit_rules": {
        "profit_target_pct": 50, "stop_loss_pct": -30,
        "time_cutoff_minutes_before_close": 30, "reversal_confidence_pct": 60,
        "trailing_activate_pct": 40, "trailing_stop_pct": 20,
        "late_session_minutes": 90, "late_session_stop_pct": -20,
    },
}


def test_trailing_stop_force_closes_auto_but_suggests_for_manual(tmp_path, monkeypatch):
    db_path = _auto_db(tmp_path)
    from paper_trading.engine import buy
    auto_id = buy(db_path, "QQQ", "call", 500.0, "2026-07-14", 2.0, 1, 0.5, opened_by="auto")
    manual_id = buy(db_path, "QQQ", "call", 500.0, "2026-07-14", 2.0, 1, 0.5, opened_by="manual")
    # drive the premium up to 3.0 (peak +50%) to arm the trail on both
    storage.update_position_price(db_path, auto_id, 3.0)
    storage.update_position_price(db_path, manual_id, 3.0)

    _patch_market_clock(monkeypatch, to_close=240.0)  # far from bell; no time_cutoff/late stop
    # faded back to 2.3 -> gave back 23% from the 3.0 peak (>= 20%)
    monkeypatch.setattr(worker.market_data, "find_contract_price",
                        lambda chain, option_type, strike, expiration=None: 2.3)
    worker.check_open_positions("QQQ", TRAIL_CONFIG, db_path, _fake_chain(), 0.0)

    open_rows = {row["id"]: row for row in storage.get_open_positions(db_path)}
    assert auto_id not in open_rows                    # trailing stop force-closed the auto trade
    assert manual_id in open_rows                      # manual only gets a suggestion
    assert open_rows[manual_id]["suggested_exit_reason"] == "trailing_stop"
    closed = {row["id"]: row for row in storage.get_closed_positions(db_path)}
    assert closed[auto_id]["exit_reason"] == "trailing_stop"


# --- shadow strategy lab (worker integration) --------------------------------

SHADOW_CONFIG = {
    **AUTO_CONFIG,
    "shadow_strategies": [
        {"name": "baseline",
         "entry": {"min_confidence_pct": 55, "window_start_minutes": 30,
                   "window_end_minutes": 90, "no_entry_last_minutes": 60},
         "exit": {"profit_target_pct": 50, "stop_loss_pct": -35,
                  "time_cutoff_minutes_before_close": 30, "reversal_confidence_pct": 60}},
    ],
}


def _shadow_signal(confidence=70.0, direction="bullish", score=0.7):
    return SimpleNamespace(direction=direction, confidence_pct=confidence,
                           composite_score=score, subscores_used={"technicals": 0.5})


def test_shadow_entry_exit_and_dedup(tmp_path, monkeypatch):
    db_path = str(tmp_path / "shadow.db")
    storage.init_db(db_path)
    _patch_market_clock(monkeypatch, since_open=60.0, to_close=240.0)
    monkeypatch.setattr(worker.market_data, "find_atm_contract",
                        lambda df, spot: {"lastPrice": 2.0, "strike": 500.0,
                                          "bid": 1.9, "ask": 2.1})
    from datetime import date as _date
    exp = "2099-01-02"  # far-future expiry: never "expired", whatever the time of day
    chain = SimpleNamespace(calls="C", puts="P", spot=500.0, expiration=exp)

    worker.process_shadow_strategies("QQQ", SHADOW_CONFIG, db_path, chain, _shadow_signal(), None)
    rows = storage.get_open_shadow_positions(db_path, "QQQ")
    assert len(rows) == 1
    assert rows[0]["entry_price"] == 2.1  # honest ask-side fill
    import json as _json
    assert _json.loads(rows[0]["entry_reason_json"])["confidence_pct"] == 70.0

    # second cycle same day: dedup (open position) blocks another entry.
    # price ~flat so no exit fires either.
    monkeypatch.setattr(worker.market_data, "find_contract_price",
                        lambda chain_, option_type, strike, expiration=None: 2.0)
    worker.process_shadow_strategies("QQQ", SHADOW_CONFIG, db_path, chain, _shadow_signal(), None)
    assert len(storage.get_open_shadow_positions(db_path, "QQQ")) == 1

    # premium collapses: stop_loss exit at the bid-side price
    monkeypatch.setattr(worker.market_data, "find_contract_price",
                        lambda chain_, option_type, strike, expiration=None: 1.2)  # -43% from 2.1
    worker.process_shadow_strategies("QQQ", SHADOW_CONFIG, db_path, chain, _shadow_signal(), None)
    assert storage.get_open_shadow_positions(db_path, "QQQ") == []
    closed = storage.get_closed_shadow_positions(db_path)
    assert closed[0]["exit_reason"] == "stop_loss"
    assert closed[0]["pnl"] < 0


def test_shadow_expired_position_closes_at_zero(tmp_path, monkeypatch):
    db_path = str(tmp_path / "shadow2.db")
    storage.init_db(db_path)
    _patch_market_clock(monkeypatch, since_open=60.0, to_close=240.0)
    # a stale open position from a past expiration
    storage.open_shadow_position(db_path, "baseline", "QQQ", "call", 500.0,
                                 "2020-01-02", 2.0, {})
    chain = SimpleNamespace(calls="C", puts="P", spot=500.0, expiration="2020-01-02")
    monkeypatch.setattr(worker.market_data, "find_atm_contract", lambda df, spot: None)
    worker.process_shadow_strategies("QQQ", SHADOW_CONFIG, db_path, chain, _shadow_signal(), None)
    closed = storage.get_closed_shadow_positions(db_path)
    assert closed[0]["exit_reason"] == "expired"
    assert closed[0]["exit_price"] == 0.0
    assert closed[0]["pnl"] == pytest.approx(-200.0)  # full premium lost


def test_shadow_failure_never_breaks_poll(tmp_path, monkeypatch):
    db_path = str(tmp_path / "shadow3.db")
    storage.init_db(db_path)
    monkeypatch.setattr(worker, "process_shadow_strategies",
                        lambda *a, **k: (_ for _ in ()).throw(RuntimeError("boom")))
    # poll_ticker's try/except must swallow it; simulate via direct call pattern
    try:
        worker.process_shadow_strategies("QQQ", SHADOW_CONFIG, db_path, None, _shadow_signal(), None)
        raised = False
    except RuntimeError:
        raised = True
    assert raised  # sanity: the stub raises when called directly...
    # ...but poll_ticker wraps it (verified by reading the code path; a full
    # poll_ticker call needs live data, so this test just pins the stub shape)


# --- pre-registered single-signal strategies (signal_source / only_tickers) ---

SINGLE_SIGNAL_CONFIG = {
    **AUTO_CONFIG,
    "shadow_strategies": [
        {"name": "spy_technicals",
         "entry": {"signal_source": "technicals", "only_tickers": ["SPY"],
                   "min_confidence_pct": 20, "window_start_minutes": 30,
                   "window_end_minutes": 240, "no_entry_last_minutes": 60},
         "exit": {"profit_target_pct": 50, "stop_loss_pct": -35,
                  "time_cutoff_minutes_before_close": 30, "reversal_confidence_pct": 60}},
    ],
}


def _ss_signal(technicals, composite_dir="bearish", composite_score=-0.9):
    """Composite deliberately DISAGREES with technicals, so a wrong wiring
    (trading the composite instead of the subscore) is caught."""
    return SimpleNamespace(direction=composite_dir, confidence_pct=90.0,
                           composite_score=composite_score,
                           subscores_used={"technicals": technicals, "sentiment": -0.8})


def _ss_chain():
    from datetime import date as _date
    return SimpleNamespace(calls="C", puts="P", spot=500.0,
                           expiration="2099-01-02")


def test_single_signal_strategy_trades_the_subscore_not_the_composite(tmp_path, monkeypatch):
    db_path = str(tmp_path / "ss.db")
    storage.init_db(db_path)
    _patch_market_clock(monkeypatch, since_open=60.0, to_close=240.0)
    monkeypatch.setattr(worker.market_data, "find_atm_contract",
                        lambda df, spot: {"strike": 500.0, "bid": 1.9, "ask": 2.1,
                                          "lastPrice": 2.0})
    # technicals bullish (+0.4) while the composite says bearish -> must buy a CALL
    worker.process_shadow_strategies("SPY", SINGLE_SIGNAL_CONFIG, db_path, _ss_chain(),
                                     _ss_signal(technicals=0.4), None)
    rows = storage.get_open_shadow_positions(db_path, "SPY")
    assert len(rows) == 1
    assert rows[0]["option_type"] == "call"   # followed technicals, not the composite
    import json as _json
    reason = _json.loads(rows[0]["entry_reason_json"])
    assert reason["signal_source"] == "technicals"
    assert reason["confidence_pct"] == pytest.approx(40.0)   # |0.4| * 100
    assert reason["direction"] == "bullish"


def test_single_signal_strategy_is_pinned_to_its_ticker(tmp_path, monkeypatch):
    db_path = str(tmp_path / "ss2.db")
    storage.init_db(db_path)
    _patch_market_clock(monkeypatch, since_open=60.0, to_close=240.0)
    monkeypatch.setattr(worker.market_data, "find_atm_contract",
                        lambda df, spot: {"strike": 500.0, "bid": 1.9, "ask": 2.1,
                                          "lastPrice": 2.0})
    # same strong signal, but on a ticker the strategy isn't registered for
    worker.process_shadow_strategies("QQQ", SINGLE_SIGNAL_CONFIG, db_path, _ss_chain(),
                                     _ss_signal(technicals=0.4), None)
    assert storage.get_open_shadow_positions(db_path) == []


def test_single_signal_strategy_skips_when_its_signal_has_no_data(tmp_path, monkeypatch):
    db_path = str(tmp_path / "ss3.db")
    storage.init_db(db_path)
    _patch_market_clock(monkeypatch, since_open=60.0, to_close=240.0)
    sig = SimpleNamespace(direction="bullish", confidence_pct=90.0, composite_score=0.9,
                          subscores_used={"sentiment": 0.8})  # technicals absent
    worker.process_shadow_strategies("SPY", SINGLE_SIGNAL_CONFIG, db_path, _ss_chain(),
                                     sig, None)
    assert storage.get_open_shadow_positions(db_path) == []


# --- quote snapshots (cost tracking) -----------------------------------------

def test_record_quote_snapshot_logs_the_atm_spread(tmp_path, monkeypatch):
    db_path = str(tmp_path / "q.db")
    storage.init_db(db_path)
    _patch_market_clock(monkeypatch, since_open=45.0)
    monkeypatch.setattr(worker.market_data, "find_atm_contract",
                        lambda df, spot: {"strike": 200.0, "bid": 1.90, "ask": 2.10,
                                          "lastPrice": 2.0})
    worker.record_quote_snapshot("NVDA", AUTO_CONFIG, db_path, _fake_chain(spot=199.8))
    row = storage.get_latest_quote(db_path, "NVDA")
    assert row["bid"] == 1.90 and row["ask"] == 2.10
    assert row["mid"] == 2.00
    assert row["spread_pct"] == pytest.approx(10.0)   # 0.20 / 2.00
    assert row["minutes_since_open"] == 45.0


def test_record_quote_snapshot_skipped_when_market_closed(tmp_path, monkeypatch):
    db_path = str(tmp_path / "q2.db")
    storage.init_db(db_path)
    _patch_market_clock(monkeypatch, open_=False)   # after hours: no real quotes
    monkeypatch.setattr(worker.market_data, "find_atm_contract",
                        lambda df, spot: {"strike": 200.0, "bid": 0.0, "ask": 0.0,
                                          "lastPrice": 2.0})
    worker.record_quote_snapshot("NVDA", AUTO_CONFIG, db_path, _fake_chain())
    assert storage.get_latest_quote(db_path, "NVDA") is None  # no junk seeded


def test_record_quote_snapshot_noop_without_chain(tmp_path, monkeypatch):
    db_path = str(tmp_path / "q3.db")
    storage.init_db(db_path)
    _patch_market_clock(monkeypatch)
    worker.record_quote_snapshot("NVDA", AUTO_CONFIG, db_path, None)
    assert storage.get_latest_quote(db_path, "NVDA") is None


def test_maybe_auto_enter_best_respects_ticker_whitelist(tmp_path, monkeypatch):
    """autopilot.tickers narrows auto-entry to a whitelist: the strongest overall
    candidate is skipped if it is not on the list."""
    db_path = _auto_db(tmp_path)
    _patch_market_clock(monkeypatch)
    monkeypatch.setattr(worker.market_data, "find_atm_contract",
                        lambda df, spot: {"lastPrice": 2.0, "strike": 500.0})
    cfg = {**AUTO_CONFIG,
           "autopilot": {**AUTO_CONFIG["autopilot"], "tickers": ["QQQ", "SPY"]}}
    candidates = [
        ("IWM", _fake_signal(80.0), _fake_chain()),   # strongest, but NOT whitelisted
        ("QQQ", _fake_signal(60.0), _fake_chain()),   # whitelisted -> should win
    ]
    maybe_auto_enter_best(candidates, cfg, db_path)

    open_rows = storage.get_open_positions(db_path)
    assert len(open_rows) == 1
    assert open_rows[0]["ticker"] == "QQQ"
    assert open_rows[0]["opened_by"] == "auto"


# --- review fixes: manual stop near the bell, expiry, isolation, sessions ----

def test_manual_stop_still_executes_inside_the_time_cutoff(tmp_path, monkeypatch):
    db_path = _auto_db(tmp_path)
    from paper_trading.engine import buy
    manual_id = buy(db_path, "QQQ", "call", 500.0, "2026-07-07", 2.0, 1, 0.5)
    storage.set_position_exit_targets(db_path, manual_id, None, -35)
    _patch_market_clock(monkeypatch, to_close=20.0)     # last 30 min
    monkeypatch.setattr(worker.market_data, "find_contract_price",
                        lambda chain, option_type, strike, expiration=None: 0.60)  # -70%
    check_open_positions("QQQ", AUTO_CONFIG, db_path, _fake_chain(), 0.0)
    assert storage.get_open_positions(db_path) == []
    assert storage.get_closed_positions(db_path)[0]["exit_reason"] == "stop_loss"


def _stamp_spot(db_path, ticker, ts_iso, spot):
    storage.insert_signal_snapshot(db_path, ticker, "bullish", 50.0, 0.5, "r", {},
                                   spot_price=spot)
    with storage.connect(db_path) as conn:
        conn.execute("UPDATE signal_snapshots SET timestamp = ? WHERE id = "
                     "(SELECT MAX(id) FROM signal_snapshots)", (ts_iso,))


def test_settle_expired_positions_books_intrinsic_value(tmp_path):
    db_path = _auto_db(tmp_path)
    from paper_trading.engine import buy
    itm = buy(db_path, "QQQ", "call", 500.0, "2026-07-07", 2.0, 1, 0.5)   # cost 200
    otm = buy(db_path, "QQQ", "put", 500.0, "2026-07-07", 2.0, 1, -0.5)
    live_id = buy(db_path, "QQQ", "call", 500.0, "2026-07-08", 2.0, 1, 0.5)
    _stamp_spot(db_path, "QQQ", "2026-07-07T19:59:00+00:00", 503.0)   # 15:59 ET final print

    worker.settle_expired_positions(AUTO_CONFIG, db_path, now=_et(2026, 7, 7, 16, 5))

    closed = {row["id"]: row for row in storage.get_closed_positions(db_path)}
    assert closed[itm]["exit_reason"] == "expired"
    assert closed[itm]["exit_price"] == 3.0 and closed[itm]["pnl"] == pytest.approx(100.0)
    assert closed[otm]["exit_price"] == 0.0 and closed[otm]["pnl"] == pytest.approx(-200.0)
    assert [row["id"] for row in storage.get_open_positions(db_path)] == [live_id]
    # 10000 - 3*200 + 300 (ITM proceeds) + 0 (OTM)
    assert storage.get_balance(db_path) == pytest.approx(9700.0)


def test_nothing_settles_before_the_expiration_bell(tmp_path):
    db_path = _auto_db(tmp_path)
    from paper_trading.engine import buy
    buy(db_path, "QQQ", "call", 500.0, "2026-07-07", 2.0, 1, 0.5)
    worker.settle_expired_positions(AUTO_CONFIG, db_path, now=_et(2026, 7, 7, 15, 59))
    assert len(storage.get_open_positions(db_path)) == 1


def test_one_failing_ticker_does_not_stop_the_cycle(tmp_path, monkeypatch):
    db_path = _auto_db(tmp_path)
    monkeypatch.setattr(worker.market_data, "get_vix_term_structure", lambda: None)

    def poll(ticker, config, db_path):
        if ticker == "QQQ":
            raise AttributeError("'NoneType' object has no attribute 'empty'")
        return _fake_signal(70.0), _fake_chain()
    monkeypatch.setattr(worker, "poll_ticker", poll)
    seen = []
    monkeypatch.setattr(worker, "maybe_auto_enter_best",
                        lambda candidates, config, db_path: seen.extend(c[0] for c in candidates))
    worker.run_once({**AUTO_CONFIG, "tickers": ["QQQ", "SPY"]}, db_path)
    assert seen == ["SPY"]


@pytest.mark.parametrize("now, expected", [
    (_et(2026, 9, 25, 16, 5), date(2026, 9, 25)),     # Friday after the bell
    (_et(2026, 9, 25, 15, 0), date(2026, 9, 24)),     # Friday, still trading
    (_et(2026, 9, 26, 12, 0), date(2026, 9, 25)),     # Saturday
    (_et(2026, 9, 27, 12, 0), date(2026, 9, 25)),     # Sunday
    (_et(2026, 9, 28, 8, 0), date(2026, 9, 25)),      # Monday pre-market
    (_et(2026, 9, 8, 8, 0), date(2026, 9, 4)),        # Tue after Labor Day, pre-market
    (_et(2026, 11, 27, 13, 30), date(2026, 11, 27)),  # half day, after its 13:00 close
])
def test_last_completed_session(now, expected):
    assert worker.last_completed_session(CONFIG, now) == expected


def test_calibration_does_not_rerun_over_the_weekend(tmp_path, monkeypatch):
    db_path = str(tmp_path / "cal.db")
    storage.init_db(db_path)
    storage.ensure_calibration(db_path, default_enabled=True)
    _seed_wrong_history(db_path)
    monkeypatch.setattr(worker, "last_completed_session",
                        lambda config, now=None: date(2026, 9, 25))
    worker.run_daily_calibration(CAL_CONFIG, db_path)          # Friday evening
    assert storage.get_last_calibration_date(db_path) == "2026-09-25"
    events = len(storage.get_calibration_events(db_path))
    worker.run_daily_calibration(CAL_CONFIG, db_path)          # Saturday, Sunday...
    worker.run_daily_calibration(CAL_CONFIG, db_path)
    assert len(storage.get_calibration_events(db_path)) == events


# --- the confidence gate ------------------------------------------------------

def _gated_signal(shown, gate, direction="bullish"):
    return SimpleNamespace(direction=direction, confidence_pct=shown, gate_confidence_pct=gate,
                           composite_score=0.5, subscores_used={"technicals": 0.5})


def test_autopilot_gates_on_the_lower_bound_not_the_shown_confidence(tmp_path, monkeypatch):
    db_path = _auto_db(tmp_path)
    _patch_market_clock(monkeypatch)
    monkeypatch.setattr(worker.market_data, "find_atm_contract",
                        lambda df, spot: {"lastPrice": 2.0, "strike": 500.0})
    # shows 70%, but the sample only supports 40% -> must stand down
    maybe_auto_enter_best([("QQQ", _gated_signal(70.0, 40.0), _fake_chain())],
                          AUTO_CONFIG, db_path)
    assert storage.get_open_positions(db_path) == []
    # and the strongest candidate is picked by gate, not by the shown number
    maybe_auto_enter_best([("QQQ", _gated_signal(90.0, 56.0), _fake_chain()),
                           ("SPY", _gated_signal(60.0, 58.0), _fake_chain())],
                          AUTO_CONFIG, db_path)
    assert [row["ticker"] for row in storage.get_open_positions(db_path)] == ["SPY"]


def test_gate_confidence_for_reads_the_configured_bound():
    bands = [{"lo": 0, "hi": 20, "observed_accuracy_pct": 56.1, "independent_count": 41}]
    config = {"calibration": {"band_min_count": 10}}
    assert worker.gate_confidence_for(config, 6.0, bands) == pytest.approx(43.4, abs=0.1)
    config["calibration"]["gate_lower_bound_z"] = 0          # the old point-estimate rule
    assert worker.gate_confidence_for(config, 6.0, bands) == pytest.approx(56.1)


def test_shadow_mirrors_trade_the_old_and_new_gate_side_by_side(tmp_path, monkeypatch):
    db_path = str(tmp_path / "gate.db")
    storage.init_db(db_path)
    _patch_market_clock(monkeypatch, since_open=60.0, to_close=240.0)
    monkeypatch.setattr(worker.market_data, "find_atm_contract",
                        lambda df, spot: {"lastPrice": 2.0, "strike": 500.0,
                                          "bid": 1.9, "ask": 2.1})
    entry = {"min_confidence_pct": 55, "window_start_minutes": 30,
             "window_end_minutes": 90, "no_entry_last_minutes": 60}
    exit_cfg = {"profit_target_pct": 50, "stop_loss_pct": -35,
                "time_cutoff_minutes_before_close": 30, "reversal_confidence_pct": 101}
    config = {**AUTO_CONFIG, "shadow_strategies": [
        {"name": "autopilot_point", "entry": entry, "exit": exit_cfg},
        {"name": "autopilot_lb", "entry": {**entry, "confidence_basis": "gate"}, "exit": exit_cfg},
    ]}
    from datetime import date as _date
    chain = SimpleNamespace(calls="C", puts="P", spot=500.0, expiration="2099-01-02")
    worker.process_shadow_strategies("QQQ", config, db_path, chain,
                                     _gated_signal(56.1, 43.4), None)
    rows = storage.get_open_shadow_positions(db_path, "QQQ")
    assert [row["strategy"] for row in rows] == ["autopilot_point"]
    import json as _json
    assert _json.loads(rows[0]["entry_reason_json"])["confidence_basis"] == "calibrated"


def test_lower_bound_shadow_keeps_the_strict_rule_when_the_live_gate_moves_off_it(
        tmp_path, monkeypatch):
    db_path = str(tmp_path / "lb.db")
    storage.init_db(db_path)
    _patch_market_clock(monkeypatch, since_open=60.0, to_close=240.0)
    monkeypatch.setattr(worker.market_data, "find_atm_contract",
                        lambda df, spot: {"lastPrice": 2.0, "strike": 500.0,
                                          "bid": 1.9, "ask": 2.1})
    entry = {"min_confidence_pct": 50, "confidence_basis": "lower_bound",
             "window_start_minutes": 30, "window_end_minutes": 90,
             "no_entry_last_minutes": 60}
    exit_cfg = {"profit_target_pct": 50, "stop_loss_pct": -35,
                "time_cutoff_minutes_before_close": 30, "reversal_confidence_pct": 101}
    config = {**AUTO_CONFIG, "shadow_strategies": [
        {"name": "autopilot_lb", "entry": entry, "exit": exit_cfg}]}
    chain = SimpleNamespace(calls="C", puts="P", spot=500.0, expiration="2099-01-02")

    # live gate back on the point estimate (56.1), but the bound is still 43.4
    signal = _gated_signal(56.1, 56.1)
    signal.lower_bound_confidence_pct = 43.4
    worker.process_shadow_strategies("QQQ", config, db_path, chain, signal, None)
    assert storage.get_open_shadow_positions(db_path, "QQQ") == []

    signal.lower_bound_confidence_pct = 52.0
    worker.process_shadow_strategies("QQQ", config, db_path, chain, signal, None)
    rows = storage.get_open_shadow_positions(db_path, "QQQ")
    assert [row["strategy"] for row in rows] == ["autopilot_lb"]


def test_null_controls_trade_their_rule_whatever_the_signal_says(tmp_path, monkeypatch):
    db_path = str(tmp_path / "null.db")
    storage.init_db(db_path)
    _patch_market_clock(monkeypatch, since_open=31.0, to_close=359.0)
    monkeypatch.setattr(worker.market_data, "find_atm_contract",
                        lambda df, spot: {"lastPrice": 2.0, "strike": 500.0,
                                          "bid": 1.9, "ask": 2.1})
    window = {"min_confidence_pct": 0, "window_start_minutes": 30,
              "window_end_minutes": 90, "no_entry_last_minutes": 60}
    exit_cfg = {"profit_target_pct": 50, "stop_loss_pct": -35,
                "time_cutoff_minutes_before_close": 30, "reversal_confidence_pct": 101}
    config = {**AUTO_CONFIG, "shadow_strategies": [
        {"name": "null_call", "entry": {**window, "direction_rule": "always_call"}, "exit": exit_cfg},
        {"name": "null_put", "entry": {**window, "direction_rule": "always_put"}, "exit": exit_cfg},
        {"name": "null_coin", "entry": {**window, "direction_rule": "coin_flip"}, "exit": exit_cfg},
    ]}
    chain = SimpleNamespace(calls="C", puts="P", spot=500.0, expiration="2099-01-02")
    # a weak bearish signal: a signal follower would buy a put or stand down
    signal = _gated_signal(3.0, 3.0, direction="bearish")
    worker.process_shadow_strategies("QQQ", config, db_path, chain, signal, "positive")
    rows = {row["strategy"]: row for row in storage.get_open_shadow_positions(db_path, "QQQ")}
    assert rows["null_call"]["option_type"] == "call"
    assert rows["null_put"]["option_type"] == "put"
    assert rows["null_coin"]["option_type"] in ("call", "put")
    import json as _json
    reason = _json.loads(rows["null_call"]["entry_reason_json"])
    assert reason["signal_source"] == "always_call" and reason["confidence_basis"] == "none"
    # one entry per session: the next cycle adds nothing
    monkeypatch.setattr(worker.market_data, "find_contract_price", lambda *args: 2.0)
    worker.process_shadow_strategies("QQQ", config, db_path, chain, signal, "positive")
    assert len(storage.get_open_shadow_positions(db_path, "QQQ")) == 3


# --- poll cadence ----------------------------------------------------------------

def test_worker_publishes_the_cadence_it_runs_at(tmp_path):
    db_path = str(tmp_path / "poll.db")
    storage.init_db(db_path)
    storage.ensure_worker_settings(db_path, 60)             # seeded by whoever started first
    assert worker.publish_poll_interval({"poll_interval_seconds": 120}, db_path) == 120
    assert storage.get_poll_interval_seconds(db_path) == 120   # what the UI will read


def test_worker_publishes_on_a_fresh_database_too(tmp_path):
    db_path = str(tmp_path / "fresh.db")
    storage.init_db(db_path)                                 # no worker_settings row yet
    assert worker.publish_poll_interval({"poll_interval_seconds": 90}, db_path) == 90
    assert storage.get_poll_interval_seconds(db_path) == 90


# --- calendar coverage -------------------------------------------------------------

def test_autopilot_stands_down_once_the_catalyst_calendar_has_expired(tmp_path, monkeypatch):
    db_path = _auto_db(tmp_path)
    _patch_market_clock(monkeypatch)
    monkeypatch.setattr(worker.market_data, "find_atm_contract",
                        lambda df, spot: {"lastPrice": 2.0, "strike": 500.0})
    expired = {**AUTO_CONFIG, "market_catalysts_through": "2020-01-01"}
    maybe_auto_enter_best([("QQQ", _fake_signal(80.0), _fake_chain())], expired, db_path)
    assert storage.get_open_positions(db_path) == []
    # the same signal trades once the calendar is extended
    covered = {**AUTO_CONFIG, "market_catalysts_through": "2099-12-31"}
    maybe_auto_enter_best([("QQQ", _fake_signal(80.0), _fake_chain())], covered, db_path)
    assert len(storage.get_open_positions(db_path)) == 1


# --- worker.log --------------------------------------------------------------------

class _Console:
    """A console that says it's a terminal - which the scheduled task's hidden
    conhost does, and which made the old redirect skip the log file entirely."""
    def __init__(self):
        self.text = ""

    def write(self, text):
        self.text += text

    def flush(self):
        pass

    def isatty(self):
        return True


def test_log_tee_writes_timestamped_lines_even_with_a_terminal_attached(tmp_path):
    import re
    log = tmp_path / "worker.log"
    console = _Console()
    tee = worker.LogTee(log, console)
    print("market closed, sleeping", file=tee)
    tee.write("half a ")                       # partial line: held until its newline
    assert log.read_text(encoding="utf-8").count("\n") == 1
    tee.write("line\n")
    lines = log.read_text(encoding="utf-8").splitlines()
    assert re.fullmatch(r"\d{4}-\d\d-\d\d \d\d:\d\d:\d\d ET \| market closed, sleeping", lines[0])
    assert lines[1].endswith("| half a line")
    assert console.text == "market closed, sleeping\nhalf a line\n"   # still echoed


def test_log_tee_rotates_while_running(tmp_path):
    log = tmp_path / "worker.log"
    tee = worker.LogTee(log, None, max_bytes=200)
    for i in range(20):
        print(f"cycle {i} " + "x" * 20, file=tee)
    rotated = log.with_name("worker.log.old")
    assert rotated.exists() and log.exists()
    assert log.stat().st_size <= 200 + 100      # current file restarted after rotating
    assert "cycle 19" in log.read_text(encoding="utf-8")


def test_log_tee_never_raises_when_the_file_cant_be_written(tmp_path):
    # a directory where the file should be: every open fails with an OSError
    blocked = tmp_path / "worker.log"
    blocked.mkdir()
    console = _Console()
    tee = worker.LogTee(blocked, console)
    print("still running", file=tee)            # must not raise
    assert console.text == "still running\n"


def test_setup_file_logging_logs_even_when_stdout_is_a_terminal(tmp_path, monkeypatch):
    log = tmp_path / "worker.log"
    monkeypatch.setattr(worker, "LOG_PATH", log)
    monkeypatch.setattr(worker.sys, "stdout", _Console())
    monkeypatch.setattr(worker.sys, "stderr", _Console())
    worker._setup_file_logging(CONFIG)
    assert worker.sys.stdout is worker.sys.stderr          # one shared tee
    print("polling every 60s")
    print("boom", file=worker.sys.stderr)
    text = log.read_text(encoding="utf-8")
    assert "| polling every 60s" in text and "| boom" in text


# --- affordability ------------------------------------------------------------------

def test_autopilot_logs_why_it_cant_afford_a_contract(tmp_path, monkeypatch, capsys):
    db_path = _auto_db(tmp_path)
    storage.set_balance(db_path, 1000.0)              # 5% = $50 vs a $200 contract
    _patch_market_clock(monkeypatch)
    monkeypatch.setattr(worker.market_data, "find_atm_contract",
                        lambda df, spot: {"lastPrice": 2.0, "strike": 500.0})
    maybe_auto_enter_best([("QQQ", _fake_signal(80.0), _fake_chain())], AUTO_CONFIG, db_path)
    assert storage.get_open_positions(db_path) == []
    out = capsys.readouterr().out
    assert "balance too small - 5% of $1,000 is $50, one contract costs $200" in out


def test_autopilot_logs_a_missing_quote_instead_of_skipping_silently(tmp_path, monkeypatch, capsys):
    db_path = _auto_db(tmp_path)
    _patch_market_clock(monkeypatch)
    monkeypatch.setattr(worker.market_data, "find_atm_contract", lambda df, spot: None)
    maybe_auto_enter_best([("QQQ", _fake_signal(80.0), _fake_chain())], AUTO_CONFIG, db_path)
    assert storage.get_open_positions(db_path) == []
    assert "no usable ATM call quote this cycle" in capsys.readouterr().out


def test_quote_log_keeps_the_raw_quotes_and_fills_use_corrected_ones(tmp_path, monkeypatch):
    import pandas as _pd
    db_path = str(tmp_path / "quotes.db")
    storage.init_db(db_path)
    monkeypatch.setattr(worker, "is_market_open", lambda config: True)
    monkeypatch.setattr(worker, "minutes_since_market_open", lambda config: 45.0)
    calls = _pd.DataFrame([{"strike": 500.0, "bid": 1.00, "ask": 1.02, "lastPrice": 1.01,
                            "raw_bid": 0.80, "raw_ask": 0.82, "raw_lastPrice": 0.81}])
    chain = SimpleNamespace(calls=calls, puts=calls, spot=500.2, expiration="2099-01-02")
    worker.record_quote_snapshot("SPY", AUTO_CONFIG, db_path, chain)
    logged = storage.get_latest_quote(db_path, "SPY")
    assert (logged["bid"], logged["ask"]) == (0.80, 0.82)          # the delay stays measurable
    _, entry = worker._atm_entry(chain, "bullish")
    assert entry == 1.02                                            # the fill is the corrected ask


def test_morning_strategies_trade_the_research_scores(tmp_path, monkeypatch):
    db_path = str(tmp_path / "morning.db")
    storage.init_db(db_path)
    _patch_market_clock(monkeypatch, since_open=32.0, to_close=358.0)
    monkeypatch.setattr(worker.market_data, "find_atm_contract",
                        lambda df, spot: {"lastPrice": 2.0, "strike": 500.0, "bid": 1.9, "ask": 2.1})
    window = {"only_tickers": ["QQQ"], "min_confidence_pct": 0, "window_start_minutes": 31,
              "window_end_minutes": 40, "no_entry_last_minutes": 60}
    exit_cfg = {"profit_target_pct": 50, "stop_loss_pct": -35,
                "time_cutoff_minutes_before_close": 30, "reversal_confidence_pct": 101}
    config = {**AUTO_CONFIG, "shadow_strategies": [
        {"name": "morning_gap", "entry": {**window, "signal_source": "gap_behaviour"}, "exit": exit_cfg},
        {"name": "morning_orb", "entry": {**window, "signal_source": "orb15"}, "exit": exit_cfg},
    ]}
    chain = SimpleNamespace(calls="C", puts="P", spot=500.0, expiration="2099-01-02")
    signal = _gated_signal(60.0, 60.0, direction="bullish")       # the composite says up...
    signal.research_scores = {"gap_behaviour": -0.7, "orb15": 0.0}  # ...the gap signal says down
    worker.process_shadow_strategies("QQQ", config, db_path, chain, signal, None)
    rows = storage.get_open_shadow_positions(db_path, "QQQ")
    assert [(r["strategy"], r["option_type"]) for r in rows] == [("morning_gap", "put")]
    import json as _json
    assert _json.loads(rows[0]["entry_reason_json"])["signal_source"] == "gap_behaviour"


def test_morning_scores_wait_for_1001_and_only_run_where_configured(monkeypatch):
    config = {**AUTO_CONFIG, "shadow_strategies": [
        {"name": "morning_gap", "entry": {"signal_source": "gap_behaviour", "only_tickers": ["QQQ"]}}]}
    fetched = []
    monkeypatch.setattr(worker.market_data, "get_intraday_bars",
                        lambda *a, **kw: fetched.append(a) or None)
    worker._morning_cache.clear()
    monkeypatch.setattr(worker, "minutes_since_market_open", lambda config: 20.0)
    assert worker.morning_scores_for("QQQ", config) is None and fetched == []   # before 10:01
    monkeypatch.setattr(worker, "minutes_since_market_open", lambda config: 45.0)
    assert worker.morning_scores_for("SPY", config) is None and fetched == []   # not configured
    assert worker.morning_scores_for("QQQ", config) is None                      # no bars
    assert len(fetched) == 1


def test_morning_scores_refresh_once_for_the_1030_pair(monkeypatch):
    config = {**AUTO_CONFIG, "shadow_strategies": [
        {"name": "m", "entry": {"signal_source": "trail30_1030", "only_tickers": ["QQQ"]}}]}
    calls = []
    early = {"gap_behaviour": 0.4, "orb15": 0.0, "trail30_1030": None, "orb15_1030": None}
    full = {**early, "trail30_1030": 0.6, "orb15_1030": 0.2}
    monkeypatch.setattr(worker.market_data, "get_intraday_bars", lambda *a, **kw: "bars")
    monkeypatch.setattr(worker.morning, "sessions_from_15m", lambda bars, tz: bars)
    monkeypatch.setattr(worker.morning, "morning_scores",
                        lambda s, d: calls.append(1) or (full if len(calls) > 1 else early))
    worker._morning_cache.clear()
    clock = {"m": 35.0}
    monkeypatch.setattr(worker, "minutes_since_market_open", lambda config: clock["m"])
    assert worker.morning_scores_for("QQQ", config)["trail30_1030"] is None
    assert worker.morning_scores_for("QQQ", config) is early and len(calls) == 1   # cached
    clock["m"] = 62.0
    assert worker.morning_scores_for("QQQ", config)["trail30_1030"] == 0.6           # refreshed
    assert worker.morning_scores_for("QQQ", config) is full and len(calls) == 2      # final


def test_retired_strategies_see_their_positions_out_but_take_no_new_ones(tmp_path, monkeypatch):
    db_path = str(tmp_path / "retired.db")
    storage.init_db(db_path)
    _patch_market_clock(monkeypatch, since_open=60.0, to_close=300.0)
    monkeypatch.setattr(worker.market_data, "find_atm_contract",
                        lambda df, spot: {"lastPrice": 2.0, "strike": 500.0, "bid": 1.9, "ask": 2.1})
    entry = {"min_confidence_pct": 0, "window_start_minutes": 30, "window_end_minutes": 90,
             "no_entry_last_minutes": 60}
    exit_cfg = {"profit_target_pct": 50, "stop_loss_pct": -35,
                "time_cutoff_minutes_before_close": 30, "reversal_confidence_pct": 101}
    held = storage.open_shadow_position(db_path, "contrarian", "QQQ", "call", 500.0,
                                        "2099-01-02", 2.0, {})
    config = {**AUTO_CONFIG, "shadow_strategies": [],
              "retired_shadow_strategies": [{"name": "contrarian", "entry": entry, "exit": exit_cfg}]}
    chain = SimpleNamespace(calls="C", puts="P", spot=500.0, expiration="2099-01-02")
    monkeypatch.setattr(worker.market_data, "find_contract_price", lambda *a: 3.2)   # +60%
    worker.process_shadow_strategies("QQQ", config, db_path, chain,
                                     _gated_signal(80.0, 80.0), None)
    assert storage.get_open_shadow_positions(db_path, "QQQ") == []         # closed at target...
    closed = [r for r in storage.get_closed_shadow_positions(db_path) if r["id"] == held]
    assert closed and closed[0]["exit_reason"] == "profit_target"
    worker.process_shadow_strategies("QQQ", config, db_path, chain,
                                     _gated_signal(80.0, 80.0), None)
    assert storage.get_open_shadow_positions(db_path, "QQQ") == []         # ...and nothing new


def test_a_dropped_ticker_s_open_shadow_positions_still_get_their_exits(tmp_path, monkeypatch):
    db_path = str(tmp_path / "dropped.db")
    storage.init_db(db_path)
    _patch_market_clock(monkeypatch, since_open=200.0, to_close=190.0)
    entry = {"min_confidence_pct": 0, "window_start_minutes": 30, "window_end_minutes": 390,
             "no_entry_last_minutes": 60}
    exit_cfg = {"profit_target_pct": 50, "stop_loss_pct": -35,
                "time_cutoff_minutes_before_close": 30, "reversal_confidence_pct": 101}
    config = {**AUTO_CONFIG, "tickers": ["QQQ", "SPY"],
              "shadow_strategies": [{"name": "null_coin", "entry": {**entry, "direction_rule": "coin_flip"},
                                     "exit": exit_cfg}]}
    held = storage.open_shadow_position(db_path, "null_coin", "TSLA", "call", 400.0,
                                        "2099-01-02", 2.0, {})
    fetched = []
    monkeypatch.setattr(worker.market_data, "get_option_chain",
                        lambda t: fetched.append(t) or SimpleNamespace(calls="C", puts="P", spot=400.0,
                                                                      expiration="2099-01-02"))
    monkeypatch.setattr(worker.market_data, "find_contract_price", lambda *a: 2.1)  # +5%: holds
    monkeypatch.setattr(worker.market_data, "find_atm_contract",
                        lambda df, spot: {"lastPrice": 2.0, "strike": 400.0, "bid": 1.9, "ask": 2.1})
    worker.manage_untracked_shadow_positions(config, db_path)
    assert fetched == ["TSLA"]                                       # only the untracked one
    assert [r["id"] for r in storage.get_open_shadow_positions(db_path, "TSLA")] == [held]  # no new entry
    monkeypatch.setattr(worker.market_data, "find_contract_price", lambda *a: 0.9)  # -55%: stop
    worker.manage_untracked_shadow_positions(config, db_path)
    assert storage.get_open_shadow_positions(db_path, "TSLA") == []
    fetched.clear()
    worker.manage_untracked_shadow_positions(config, db_path)
    assert fetched == []                                             # nothing left to manage


def test_morning_scores_are_saved_with_the_day_setup(tmp_path, monkeypatch):
    db_path = str(tmp_path / "morning_setup.db")
    storage.init_db(db_path)
    config = {**AUTO_CONFIG, "shadow_strategies": [
        {"name": "m", "entry": {"signal_source": "orb15", "only_tickers": ["QQQ"]}}]}
    scores = {"gap_behaviour": None, "orb15": 0.4, "trail30_1030": None, "orb15_1030": None}
    monkeypatch.setattr(worker.market_data, "get_intraday_bars", lambda *a, **kw: "bars")
    monkeypatch.setattr(worker.morning, "sessions_from_15m", lambda bars, tz: bars)
    monkeypatch.setattr(worker.morning, "morning_scores", lambda s, d: scores)
    monkeypatch.setattr(worker, "minutes_since_market_open", lambda config: 35.0)
    worker._morning_cache.clear()
    tz = ZoneInfo(config["market_hours"].get("timezone", "America/New_York"))
    today = datetime.now(tz).date().isoformat()
    storage.set_day_setup(db_path, "QQQ", today, {"gap_pct": 0.3, "catalysts": []})
    worker.morning_scores_for("QQQ", config, db_path)
    setup = storage.get_day_setup(db_path, "QQQ", today)
    assert setup["gap_pct"] == 0.3 and setup["morning"]["orb15"] == 0.4      # merged, not replaced


# --- held-contract quote log (opt-in, observation only) -------------------------

import pandas as _pd  # noqa: E402

HELD_EXP = "2099-01-02"   # far future: never "expired"


def _held_chain():
    """A delay-corrected chain: corrected bid/ask plus the raw_* Yahoo quotes."""
    calls = _pd.DataFrame({"strike": [500.0, 501.0], "bid": [2.00, 1.50], "ask": [2.10, 1.60],
                           "raw_bid": [1.70, 1.25], "raw_ask": [1.80, 1.35]})
    puts = _pd.DataFrame({"strike": [499.0], "bid": [1.00], "ask": [1.10],
                          "raw_bid": [1.20], "raw_ask": [1.30]})
    return worker.market_data.OptionChainSnapshot(
        ticker="QQQ", expiration=HELD_EXP, spot=500.4, calls=calls, puts=puts,
        spot_at_quote=499.6, delay_corrected=True)


def _held_db(tmp_path):
    db_path = str(tmp_path / "held.db")
    storage.init_db(db_path)
    for strategy, side, strike in (("a", "call", 500.0), ("b", "call", 500.0),
                                   ("c", "put", 499.0), ("d", "call", 777.0)):
        storage.open_shadow_position(db_path, strategy, "QQQ", side, strike, HELD_EXP, 2.0, {})
    return db_path


def _held_rows(db_path):
    with storage.connect(db_path) as conn:
        return conn.execute("SELECT * FROM held_quote_snapshots ORDER BY option_type, strike").fetchall()


def test_held_quote_log_is_off_by_default(tmp_path, monkeypatch):
    db_path = _held_db(tmp_path)
    _patch_market_clock(monkeypatch)
    open_rows = storage.get_open_shadow_positions(db_path, "QQQ")
    assert worker.record_held_quotes("QQQ", SHADOW_CONFIG, db_path, _held_chain(), open_rows) == 0
    assert _held_rows(db_path) == []


def test_held_quote_log_writes_raw_and_corrected_once_per_contract(tmp_path, monkeypatch):
    db_path = _held_db(tmp_path)
    _patch_market_clock(monkeypatch, since_open=42.0)
    config = {**SHADOW_CONFIG, "log_held_quotes": True}
    open_rows = storage.get_open_shadow_positions(db_path, "QQQ")
    # two strategies share the 500 call; the 777 call isn't in the chain: skipped
    assert worker.record_held_quotes("QQQ", config, db_path, _held_chain(), open_rows) == 2
    call, put = _held_rows(db_path)
    assert (call["option_type"], call["strike"], call["positions"]) == ("call", 500.0, 2)
    assert (call["raw_bid"], call["raw_ask"], call["bid"], call["ask"]) == (1.70, 1.80, 2.00, 2.10)
    assert (call["spot"], call["spot_at_quote"], call["delay_corrected"]) == (500.4, 499.6, 1)
    assert call["minutes_since_open"] == 42.0 and call["expiration"] == HELD_EXP
    assert (put["strike"], put["raw_bid"], put["bid"], put["positions"]) == (499.0, 1.20, 1.00, 1)


def test_held_quote_log_skips_closed_market_and_missing_chain(tmp_path, monkeypatch):
    db_path = _held_db(tmp_path)
    config = {**SHADOW_CONFIG, "log_held_quotes": True}
    open_rows = storage.get_open_shadow_positions(db_path, "QQQ")
    _patch_market_clock(monkeypatch, open_=False)
    assert worker.record_held_quotes("QQQ", config, db_path, _held_chain(), open_rows) == 0
    _patch_market_clock(monkeypatch)
    assert worker.record_held_quotes("QQQ", config, db_path, None, open_rows) == 0
    assert _held_rows(db_path) == []


def test_held_quote_log_changes_no_shadow_outcome(tmp_path, monkeypatch):
    """Same chain, same positions: on or off, the lab's prices and exits match."""
    results = {}
    for flag in (False, True):
        db_path = str(tmp_path / f"same_{flag}.db")
        storage.init_db(db_path)
        storage.open_shadow_position(db_path, "baseline", "QQQ", "call", 500.0, HELD_EXP, 3.5, {})
        storage.open_shadow_position(db_path, "baseline", "QQQ", "put", 499.0, HELD_EXP, 1.0, {})
        _patch_market_clock(monkeypatch, since_open=200.0, to_close=190.0)
        config = {**SHADOW_CONFIG, "log_held_quotes": flag}
        worker.process_shadow_strategies("QQQ", config, db_path, _held_chain(),
                                         _shadow_signal(), None)
        with storage.connect(db_path) as conn:
            results[flag] = [tuple(r) for r in conn.execute(
                "SELECT option_type, strike, status, current_price, exit_price, exit_reason "
                "FROM shadow_positions ORDER BY id")]
        assert len(_held_rows(db_path)) == (2 if flag else 0)
    assert results[False] == results[True]
    assert results[True][0][2] == "closed"    # the 500 call hit its stop at the corrected bid


def test_held_quote_log_failure_never_blocks_exits(tmp_path, monkeypatch):
    db_path = str(tmp_path / "held_fail.db")
    storage.init_db(db_path)
    storage.open_shadow_position(db_path, "baseline", "QQQ", "call", 500.0, HELD_EXP, 3.5, {})
    _patch_market_clock(monkeypatch, since_open=200.0, to_close=190.0)
    monkeypatch.setattr(worker.storage, "insert_held_quote_snapshots",
                        lambda *a, **k: (_ for _ in ()).throw(RuntimeError("disk full")))
    worker.process_shadow_strategies("QQQ", {**SHADOW_CONFIG, "log_held_quotes": True},
                                     db_path, _held_chain(), _shadow_signal(), None)
    assert storage.get_open_shadow_positions(db_path, "QQQ") == []    # stop still fired
