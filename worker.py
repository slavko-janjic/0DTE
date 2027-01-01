"""Background polling loop: fetches data -> computes the composite signal ->
evaluates open positions for exit conditions -> persists everything to SQLite.

Run continuously during market hours:
    python worker.py

Run a single poll cycle immediately (for testing, ignores market hours):
    python worker.py --once
"""
import argparse
import json
import os
import sys
import time
from datetime import date, datetime, timedelta
from pathlib import Path
from types import SimpleNamespace
from zoneinfo import ZoneInfo

import shares_bot
import single_instance

from analytics import accuracy, premarket_lab
from config import (
    DatabaseNotMigrated, backup_dir, check_database_location, database_path, load_settings,
    poll_interval_seconds,
)
from data import market_data
from paper_trading import autopilot_copy
from paper_trading.engine import (
    AUTO_CLOSE_REASONS, AUTO_FORCE_REASONS, buy as buy_position, calculate_contracts,
    close as close_position, evaluate_exit, explain_auto_decision, session_start_equity,
    settlement_price, should_auto_enter,
)
from paper_trading.models import Position
from paper_trading.shadow import (
    agent_book, agent_strategies, null_direction, shadow_exit_score, shadow_position_from_row,
    should_shadow_enter,
)
from signals import day_setup as day_setup_mod
from signals import indicators
from signals import morning
from signals import premarket
from signals.composite import build_recommendation, compute_signal, direction_from_score
from storage import db as storage


_HALF_DAY_CLOSE = "13:00"


def _close_time_for(config: dict, now: datetime) -> str:
    """Regular close, or 13:00 ET on NYSE early-close days."""
    if now.date().isoformat() in config.get("market_half_days", []):
        return _HALF_DAY_CLOSE
    return config["market_hours"].get("close", "16:00")


def minutes_to_market_close(config: dict, now: datetime | None = None) -> float:
    market_hours = config["market_hours"]
    tz = ZoneInfo(market_hours.get("timezone", "America/New_York"))
    now = now if now is not None else datetime.now(tz)
    close_hour, close_minute = (int(p) for p in _close_time_for(config, now).split(":"))
    close_dt = now.replace(hour=close_hour, minute=close_minute, second=0, microsecond=0)
    return (close_dt - now).total_seconds() / 60.0


def next_trading_day(config: dict, from_date: date) -> date:
    """The first weekday strictly after from_date that isn't a market holiday."""
    candidate = from_date + timedelta(days=1)
    holidays = set(config.get("market_holidays", []))
    while candidate.weekday() >= 5 or candidate.isoformat() in holidays:
        candidate += timedelta(days=1)
    return candidate


def _is_trading_day(config: dict, day: date) -> bool:
    return day.weekday() < 5 and day.isoformat() not in config.get("market_holidays", [])


def session_bounds(config: dict, day: date) -> tuple[datetime, datetime]:
    """(open, close) of the given day's regular session as aware datetimes in
    the market timezone - 13:00 close on early-close days."""
    market_hours = config["market_hours"]
    tz = ZoneInfo(market_hours.get("timezone", "America/New_York"))
    open_h, open_m = (int(p) for p in market_hours.get("open", "09:30").split(":"))
    close_hm = (_HALF_DAY_CLOSE if day.isoformat() in config.get("market_half_days", [])
                else market_hours.get("close", "16:00"))
    close_h, close_m = (int(p) for p in close_hm.split(":"))
    return (datetime(day.year, day.month, day.day, open_h, open_m, tzinfo=tz),
            datetime(day.year, day.month, day.day, close_h, close_m, tzinfo=tz))


def last_completed_session(config: dict, now: datetime | None = None) -> date:
    """The most recent trading day whose session has already closed - today
    after the bell, otherwise the trading day before. Weekends and holidays
    never produce a new one, which is what makes it a clean once-per-session key."""
    tz = ZoneInfo(config["market_hours"].get("timezone", "America/New_York"))
    now = now if now is not None else datetime.now(tz)
    day = now.astimezone(tz).date()
    if _is_trading_day(config, day) and now >= session_bounds(config, day)[1]:
        return day
    day -= timedelta(days=1)
    while not _is_trading_day(config, day):
        day -= timedelta(days=1)
    return day


def minutes_since_market_open(config: dict, now: datetime | None = None) -> float:
    market_hours = config["market_hours"]
    tz = ZoneInfo(market_hours.get("timezone", "America/New_York"))
    now = now if now is not None else datetime.now(tz)
    open_hour, open_minute = (int(p) for p in market_hours.get("open", "09:30").split(":"))
    open_dt = now.replace(hour=open_hour, minute=open_minute, second=0, microsecond=0)
    return (now - open_dt).total_seconds() / 60.0


def is_market_open(config: dict, now: datetime | None = None) -> bool:
    market_hours = config["market_hours"]
    tz = ZoneInfo(market_hours.get("timezone", "America/New_York"))
    now = now if now is not None else datetime.now(tz)
    if now.weekday() >= 5:
        return False
    if now.date().isoformat() in config.get("market_holidays", []):
        return False
    open_hour, open_minute = (int(p) for p in market_hours.get("open", "09:30").split(":"))
    close_hour, close_minute = (int(p) for p in _close_time_for(config, now).split(":"))
    open_dt = now.replace(hour=open_hour, minute=open_minute, second=0, microsecond=0)
    close_dt = now.replace(hour=close_hour, minute=close_minute, second=0, microsecond=0)
    return open_dt <= now <= close_dt


def _in_premarket_window(config: dict, now: datetime | None = None) -> bool:
    """True on a trading day when now sits in [open - window_minutes, open) -
    the slot where the pre-market day-setup pass runs. Weekends and holidays are
    excluded; the window length is configurable."""
    market_hours = config["market_hours"]
    tz = ZoneInfo(market_hours.get("timezone", "America/New_York"))
    now = now if now is not None else datetime.now(tz)
    if now.weekday() >= 5:
        return False
    if now.date().isoformat() in config.get("market_holidays", []):
        return False
    window = config.get("premarket", {}).get("window_minutes", 90)
    open_hour, open_minute = (int(p) for p in market_hours.get("open", "09:30").split(":"))
    open_dt = now.replace(hour=open_hour, minute=open_minute, second=0, microsecond=0)
    return (open_dt - timedelta(minutes=window)) <= now < open_dt


def compute_subscores(
    ticker: str, config: dict, db_path: str | None = None,
) -> tuple[dict, market_data.OptionChainSnapshot | None, float | None]:
    bars = market_data.get_intraday_bars(ticker)
    technicals = None
    if bars is not None:
        closes = bars["Close"].tolist()
        volumes = bars["Volume"].tolist()
        highs = bars["High"].tolist() if "High" in bars else None
        lows = bars["Low"].tolist() if "Low" in bars else None
        technicals = indicators.compute_technicals_score(closes, volumes, highs, lows)

    chain = market_data.get_option_chain(ticker)
    order_flow = None
    if chain is not None:
        chain = market_data.enrich_with_greeks(chain)
        call_volume = chain.calls["volume"].fillna(0).sum() if not chain.calls.empty else 0
        put_volume = chain.puts["volume"].fillna(0).sum() if not chain.puts.empty else 0
        max_pain = indicators.compute_max_pain(
            chain.calls["strike"].tolist(),
            chain.calls["openInterest"].fillna(0).tolist(),
            chain.puts["openInterest"].fillna(0).tolist(),
        ) if not chain.calls.empty and not chain.puts.empty else None
        order_flow = indicators.compute_order_flow_score(call_volume, put_volume, max_pain, chain.spot)


    # Scored against its OWN recent median, not its level: contango is the
    # normal state, so scoring the level reported "bullish" permanently (never
    # once negative in 9,874 samples). Absent until enough history exists.
    volatility_regime = None
    vix_data = market_data.get_vix_term_structure()
    if vix_data is not None:
        baselines = storage.get_vix_baselines(db_path) if db_path else None
        volatility_regime = indicators.compute_volatility_regime_score(
            vix_data["vix9d"], vix_data["vix"], vix_data["vvix"], baselines,
        )

    subscores = {
        "technicals": technicals,
        "order_flow": order_flow,
        "volatility_regime": volatility_regime,
    }
    # manual config inversions plus any auto-calibration-added per-ticker ones
    if db_path is not None:
        inversions = storage.effective_inversions(db_path, config, ticker)
    else:
        inversions = config.get("invert_categories", [])
    subscores = apply_inversions(subscores, inversions)
    spot = chain.spot if chain is not None else market_data.get_current_price(ticker)
    return subscores, chain, spot


def apply_inversions(subscores: dict, invert_categories: list[str]) -> dict:
    """Flips the sign of categories the user has marked as contrarian in
    config/settings.yaml. Stored flipped, so downstream accuracy grading
    measures each signal as it was actually used in the composite."""
    return {
        cat: (-score if cat in invert_categories and score is not None else score)
        for cat, score in subscores.items()
    }


def poll_ticker(
    ticker: str, config: dict, db_path: str,
) -> tuple[object, market_data.OptionChainSnapshot | None] | None:
    """Polls one ticker and returns (signal, chain) so run_once can pick the
    strongest auto-entry candidate across ALL tickers, not the first in list
    order. Returns None when no data was available this cycle."""
    subscores, chain, spot = compute_subscores(ticker, config, db_path)
    # read fresh each cycle so a dashboard-applied override takes effect without a restart
    weights = storage.effective_weights(db_path, config, ticker)
    signal = compute_signal(ticker, subscores, weights, config["confidence_floor_pct"])
    if signal is None:
        print(f"[{ticker}] no data available this cycle, skipping")
        return None

    # Calibrated confidence: raw stays in the `confidence` column (all grading
    # and future calibration key off raw, avoiding a feedback loop); the
    # calibrated point estimate is what gets displayed. The autopilot gates on
    # the band's lower confidence bound instead - see accuracy.gate_confidence.
    raw_confidence = signal.confidence_pct
    bands = storage.get_confidence_bands(db_path, ticker)
    signal.raw_confidence_pct = raw_confidence
    signal.gate_confidence_pct = gate_confidence_for(config, raw_confidence, bands)
    # the band's 90% lower bound whatever the live gate is set to, so a shadow
    # strategy can keep testing that rule after the autopilot moves off it
    signal.lower_bound_confidence_pct = accuracy.gate_confidence(
        raw_confidence, bands, config.get("calibration", {}).get("band_min_count", 5))
    calibrated = accuracy.calibrated_confidence(
        raw_confidence, bands, config.get("calibration", {}).get("band_min_count", 5),
    )
    if calibrated != raw_confidence:
        signal.confidence_pct = calibrated
        signal.recommendation = build_recommendation(
            ticker, signal.direction, calibrated, config["confidence_floor_pct"],
        )

    # dealer-gamma regime (rangebound vs trending) from the chain we already
    # fetched - a tactic gate + display hint, not a directional subscore
    gamma_score, gamma_regime = _gamma_from_chain(chain, config)
    # how long this direction has held - the composite itself is memoryless, so
    # persistence is tracked here (O(1), off the previous snapshot)
    direction_streak = storage.next_direction_streak(db_path, ticker, signal.direction)

    storage.insert_signal_snapshot(
        db_path, ticker, signal.direction, raw_confidence,
        signal.composite_score, signal.recommendation, signal.subscores_used,
        spot_price=spot,
        calibrated_confidence=calibrated if calibrated != raw_confidence else None,
        gamma_score=gamma_score, gamma_regime=gamma_regime,
        direction_streak=direction_streak,
    )
    print(f"[{ticker}] {signal.recommendation} (score={signal.composite_score:.2f})")

    check_open_positions(ticker, config, db_path, chain, signal.composite_score)
    # record what transacting costs right now - the one quantity here that's a
    # known toll rather than a forecast. Observation only; never blocks the loop.
    try:
        record_quote_snapshot(ticker, config, db_path, chain)
    except Exception as exc:
        print(f"[{ticker}] quote snapshot failed: {exc}")
    # shadow lab is bookkeeping only - a bug there must never break the real loop
    try:
        signal.research_scores = morning_scores_for(ticker, config, db_path)
        process_shadow_strategies(ticker, config, db_path, chain, signal,
                                  gamma_regime, direction_streak)
    except Exception as exc:
        print(f"[{ticker}] shadow lab failed: {exc}")
    return signal, chain


# ticker -> (date, scores, final): fixed for the day once the 10:30 set is in
_morning_cache: dict[str, tuple[str, dict, bool]] = {}


def _morning_tickers(config: dict) -> set[str]:
    """Tickers some shadow strategy trades a morning signal on."""
    tickers: set[str] = set()
    for strategy in config.get("shadow_strategies", []):
        entry = strategy.get("entry", {})
        if entry.get("signal_source") in morning.SIGNALS:
            tickers.update(entry.get("only_tickers") or config["tickers"])
    return tickers


def morning_scores_for(ticker: str, config: dict, db_path: str | None = None) -> dict | None:
    """The pre-registered morning signals for today (signals/morning.py), from
    Yahoo's 15-minute bars. None before 10:01 ET - the 09:45 bar must have
    closed - or when the bars can't be had. The 10:00 pair is fixed from
    10:01; the 10:30 pair joins from 10:31 (the 10:15 bar). Cached for the day
    once both are in, as the research's decisions are fixed."""
    since_open = minutes_since_market_open(config)
    if ticker not in _morning_tickers(config) or since_open < 31:
        return None
    tz = ZoneInfo(config["market_hours"].get("timezone", "America/New_York"))
    today = datetime.now(tz).date()
    cached = _morning_cache.get(ticker)
    if cached is not None and cached[0] == today.isoformat() and (cached[2] or since_open < 61):
        return cached[1]
    bars = market_data.get_intraday_bars(ticker, interval="15m", period="60d")
    scores = morning.morning_scores(morning.sessions_from_15m(bars, tz), today)
    if scores is not None:
        final = since_open >= 61 and all(name in scores for name in morning.SIGNALS_1030)
        _morning_cache[ticker] = (today.isoformat(), scores, final)
        if db_path is not None:
            # alongside the pre-market setup, so the Signals page can show them
            setup = storage.get_day_setup(db_path, ticker, today.isoformat()) or {}
            setup["morning"] = scores
            storage.set_day_setup(db_path, ticker, today.isoformat(), setup)
        print(f"[{ticker}] morning signals: " + ", ".join(
            f"{name} {value:+.2f}" if value is not None else f"{name} -"
            for name, value in scores.items()))
    return scores


def gate_confidence_for(config: dict, raw_confidence: float, bands: list[dict] | None) -> float:
    """The autopilot's gate confidence under this config's calibration knobs -
    one place, so the worker's decision and the UI's intent readout agree."""
    cal = config.get("calibration", {})
    return accuracy.gate_confidence(
        raw_confidence, bands, cal.get("band_min_count", 5),
        cal.get("gate_lower_bound_z", accuracy.DEFAULT_GATE_Z),
    )


def _gate(signal) -> float:
    """A signal's gate confidence, or its displayed one when none was set."""
    gate = getattr(signal, "gate_confidence_pct", None)
    return gate if gate is not None else signal.confidence_pct


def record_quote_snapshot(ticker: str, config: dict, db_path: str,
                          chain: market_data.OptionChainSnapshot | None) -> None:
    """Logs the ATM call's bid/ask so the intraday cost curve can be built later.
    The spread is the toll every round trip pays - unlike direction it's knowable
    in advance, and it follows a structural daily shape worth timing around.

    Market-hours only: outside them there are no live quotes (yfinance returns
    empty bid/ask), so a `--once` run after the bell would just seed the cost
    curve with junk."""
    if chain is None or not is_market_open(config):
        return
    contract = market_data.find_atm_contract(chain.calls, chain.spot)
    if contract is None:
        return
    # raw, as Yahoo sent them: the log is also how the quote delay is measured
    # (research.py calibrate), which a corrected price would hide
    bid, ask, mid, spread_pct = market_data.contract_quote(contract, raw=True)
    storage.insert_quote_snapshot(
        db_path, ticker, "call", float(contract["strike"]), chain.spot,
        bid, ask, mid, spread_pct, minutes_since_market_open(config),
    )


def record_held_quotes(ticker: str, config: dict, db_path: str,
                       chain: market_data.OptionChainSnapshot | None,
                       open_rows) -> int:
    """Logs the raw (15-minute-old) and delay-corrected bid/ask of every
    contract the shadow lab holds in this ticker, once per poll, into
    held_quote_snapshots. Opt-in: settings.yaml log_held_quotes (default off).

    Observation only - it reads the same chain row find_contract_price prices
    from and changes no fill, exit or position. One row per distinct contract
    (several strategies can hold the same one). Market hours only, like the ATM
    quote log; contracts not in this chain (another expiry) are skipped.
    Returns the number of rows written."""
    if not config.get("log_held_quotes", False):
        return 0
    if chain is None or not open_rows or not is_market_open(config):
        return 0
    held: dict[tuple, int] = {}
    for row in open_rows:
        key = (row["option_type"], float(row["strike"]), row["expiration"])
        held[key] = held.get(key, 0) + 1
    corrected = bool(getattr(chain, "delay_corrected", False))
    since_open = minutes_since_market_open(config)
    rows = []
    for (option_type, strike, expiration), count in sorted(held.items()):
        contract = market_data.find_contract_row(chain, option_type, strike, expiration)
        if contract is None:
            continue
        raw_bid, raw_ask, _, _ = market_data.contract_quote(contract, raw=True)
        bid, ask, _, _ = market_data.contract_quote(contract)
        rows.append({"option_type": option_type, "strike": strike, "expiration": expiration,
                     "spot": chain.spot, "spot_at_quote": getattr(chain, "spot_at_quote", None),
                     "raw_bid": raw_bid, "raw_ask": raw_ask, "bid": bid, "ask": ask,
                     "delay_corrected": int(corrected), "minutes_since_open": since_open,
                     "positions": count})
    return storage.insert_held_quote_snapshots(db_path, ticker, rows)


def _gamma_from_chain(chain: market_data.OptionChainSnapshot | None,
                      config: dict) -> tuple[float | None, str | None]:
    """Normalized dealer-gamma score (-1..1) and its regime label from an
    enriched chain (needs the 'gamma' + 'openInterest' columns). (None, None)
    when the chain or those columns are missing."""
    if chain is None:
        return None, None

    def _col(df, name):
        cols = getattr(df, "columns", None)
        if cols is None or name not in cols or df.empty:
            return []
        return df[name].tolist()

    score = indicators.gamma_exposure_score(
        _col(chain.calls, "gamma"), _col(chain.calls, "openInterest"),
        _col(chain.puts, "gamma"), _col(chain.puts, "openInterest"),
    )
    deadband = config.get("gamma", {}).get("deadband", 0.15)
    return score, indicators.gamma_regime(score, deadband)


def _atm_entry(chain, direction: str) -> tuple[object, float | None]:
    """(contract, ask-side entry price) the autopilot would buy for this
    direction - the ATM call for bullish, put for bearish; (None, None) when
    neutral or the chain has no usable quote."""
    lean = {"bullish": "call", "bearish": "put"}.get(direction)
    if lean is None or chain is None:
        return None, None
    df = chain.calls if lean == "call" else chain.puts
    contract = market_data.find_atm_contract(df, chain.spot)
    if contract is None:
        return None, None
    return contract, market_data.contract_entry_price(contract)  # honest fill: ask-side


def maybe_auto_enter_best(candidates: list[tuple[str, object, market_data.OptionChainSnapshot]],
                          config: dict, db_path: str) -> None:
    """Auto-pilot entry: considers this cycle's candidates strongest-first and
    opens at most ONE paper position - the top candidate whose guard rails all
    pass - tagging it 'auto' with the configured stop/target attached.
    Manual trading is unaffected - this only ADDS worker-side entries."""
    if not candidates:
        return
    if not storage.get_autopilot_enabled(db_path) or not is_market_open(config):
        return

    autopilot_cfg = config.get("autopilot", {})
    # Optional whitelist: auto-enter only these tickers (the worker still polls
    # and stores signals for ALL tickers - this only narrows what autopilot
    # trades). Empty/absent = every polled ticker is eligible.
    allowed = autopilot_cfg.get("tickers")
    if allowed:
        candidates = [c for c in candidates if c[0] in allowed]
        if not candidates:
            return
    tz_name = config["market_hours"].get("timezone", "America/New_York")
    minutes_since_open = minutes_since_market_open(config)
    minutes_to_close = minutes_to_market_close(config)
    now = datetime.now(ZoneInfo(tz_name))
    # today's scheduled high-impact catalysts (from each ticker's stored setup)
    # gate the entry; setups share the same market_catalysts list per day
    catalysts_today = day_setup_mod.catalysts_for_date(
        config.get("market_catalysts", []), now.date(), tz_name)
    minutes_to_catalyst = day_setup_mod.minutes_to_next_catalyst(catalysts_today, now, tz_name)
    # an expired hand-maintained calendar means catalysts/holidays could be
    # missing - stand down rather than trade blind
    calendar_block = day_setup_mod.calendar_blocker(config, now.date())

    # Dry-run the decision for EVERY candidate first, log a one-line intent
    # summary (the "what's it about to do" trail), then act on the top qualifier.
    # At most one entry per cycle, so a single pre-cycle rows snapshot is exact.
    open_rows = storage.get_open_positions(db_path)
    closed_rows = storage.get_closed_positions(db_path)
    balance = storage.get_balance(db_path)
    # the daily loss limit is a % of what the account was worth at the open
    loss_limit_base = session_start_equity(balance, open_rows, closed_rows, now, tz_name)
    intents = []
    for ticker, signal, chain in sorted(
        candidates, key=lambda c: _gate(c[1]), reverse=True,
    ):
        if chain is None:
            continue
        _, gamma_regime = _gamma_from_chain(chain, config)
        # price the contract it would buy BEFORE deciding, so "can the balance
        # afford it?" is part of the decision (and the log line) rather than a
        # silent skip afterwards
        contract, entry_price = _atm_entry(chain, signal.direction)
        intent = explain_auto_decision(
            ticker=ticker,
            direction=signal.direction,
            confidence_pct=_gate(signal),
            minutes_since_open=minutes_since_open,
            minutes_to_close=minutes_to_close,
            open_rows=open_rows,
            closed_rows=closed_rows,
            autopilot_cfg=autopilot_cfg,
            loss_limit_base=loss_limit_base,
            now=now,
            tz_name=tz_name,
            minutes_to_catalyst=minutes_to_catalyst,
            gamma_regime=gamma_regime,
            stand_down_reason=calendar_block,
            balance=balance,
            entry_price=entry_price,
        )
        intents.append((intent, ticker, signal, chain, contract, entry_price))

    if intents:
        summary = " | ".join(
            f"{i.ticker} {i.lean or 'neutral'} {i.confidence_pct:.0f}% "
            + ("-> WOULD ENTER" if i.would_enter else f"({i.blocker})")
            for i, *_ in intents
        )
        print(f"autopilot intent: {summary}")

    for intent, ticker, signal, chain, contract, entry_price in intents:
        if not intent.would_enter:
            continue
        option_type = intent.lean
        if contract is None or entry_price is None:
            # affordability couldn't be checked without a quote - say so, don't
            # skip in silence
            print(f"[{ticker}] autopilot would enter, but there's no usable ATM "
                  f"{option_type} quote this cycle - skipping")
            continue
        contracts = calculate_contracts(balance, autopilot_cfg.get("risk_per_trade_pct", 5), entry_price)
        if contracts <= 0:
            continue  # unreachable: the decision already checked affordability

        position_id = buy_position(
            db_path, ticker, option_type, float(contract["strike"]),
            chain.expiration, entry_price, contracts, signal.composite_score,
            opened_by="auto",
        )
        if position_id:
            storage.set_position_exit_targets(
                db_path, position_id,
                autopilot_cfg.get("profit_target_pct", 50),
                autopilot_cfg.get("stop_loss_pct", -35),
            )
            print(f"[{ticker}] AUTO-OPENED position {position_id}: {contracts}x {option_type} "
                  f"{contract['strike']:g} @ ${entry_price:.2f} "
                  f"(gate confidence {_gate(signal):.0f}%, shown {signal.confidence_pct:.0f}%)")
            return  # one entry per cycle - the strongest qualifying candidate


def check_open_positions(ticker: str, config: dict, db_path: str,
                          chain: market_data.OptionChainSnapshot | None,
                          composite_score: float) -> None:
    minutes_to_close = minutes_to_market_close(config)
    catalyst_imminent = _catalyst_imminent(config)
    for row in storage.get_open_positions(db_path):
        if row["ticker"] != ticker:
            continue
        position = Position.from_row(row)
        current_price = market_data.find_contract_price(
            chain, position.option_type, position.strike, position.expiration)
        if current_price is None:
            continue
        storage.update_position_price(db_path, position.id, current_price)
        reason = evaluate_exit(position, current_price, composite_score,
                                minutes_to_close, config["exit_rules"])
        # per-trade stop/target always executes; the global risk exits
        # (time_cutoff, trailing_stop, time_decay_stop) force-close AUTO
        # positions so a day-session is managed end to end - manual positions
        # keep suggestion-only behavior
        force_close = (reason in AUTO_CLOSE_REASONS
                       or (reason in AUTO_FORCE_REASONS and position.opened_by == "auto"))
        # imminent high-impact catalyst: don't hold an AUTO position into it
        # (force-close, overriding a weaker suggestion); manual gets a suggestion
        if not force_close and catalyst_imminent:
            if position.opened_by == "auto":
                reason, force_close = "catalyst", True
            elif not reason:
                reason = "catalyst"
        if force_close:
            pnl = close_position(db_path, position.id, current_price, reason, config.get("costs"))
            if pnl is not None:  # None = the dashboard already closed it this instant
                print(f"[{ticker}] AUTO-CLOSED position {position.id}: {reason} "
                      f"@ ${current_price:.2f} (P&L ${pnl:+,.2f})")
        elif reason:
            # time-cutoff (manual) / signal-reversal / catalyst remain suggestion-only
            storage.flag_suggested_exit(db_path, position.id, reason)
            print(f"[{ticker}] SUGGESTED EXIT for position {position.id}: {reason}")


def is_expired(config: dict, expiration: str, now: datetime | None = None) -> bool:
    """True once the expiration day's session has closed (market tz)."""
    tz = ZoneInfo(config["market_hours"].get("timezone", "America/New_York"))
    now = now if now is not None else datetime.now(tz)
    return now >= session_bounds(config, date.fromisoformat(expiration))[1]


def expiry_settlement_price(config: dict, db_path: str, ticker: str, option_type: str,
                            strike: float, expiration: str) -> float:
    """What an expired contract settles at: intrinsic value against the last
    spot the worker recorded in that day's session (a few minutes' grace past
    the bell for the final poll). 0.0 when no spot was recorded that day."""
    session_open, session_close = session_bounds(config, date.fromisoformat(expiration))
    utc = ZoneInfo("UTC")
    window = (session_open.astimezone(utc).isoformat(),
              (session_close + timedelta(minutes=5)).astimezone(utc).isoformat())
    spot = storage.get_final_spot(db_path, ticker, *window)
    if spot is None:
        spot = storage.get_final_quote_spot(db_path, ticker, *window)
    return settlement_price(option_type, strike, spot)


def settle_expired_positions(config: dict, db_path: str, now: datetime | None = None) -> None:
    """Closes every real position whose expiration session has ended, at its
    settlement value. Without this an unmanaged position (a manual one past its
    suggested time cutoff, or anything open while the worker was down) stayed
    open forever - and got re-priced against the NEXT expiry's same strike."""
    for row in storage.get_open_positions(db_path):
        if not is_expired(config, row["expiration"], now):
            continue
        price = expiry_settlement_price(config, db_path, row["ticker"], row["option_type"],
                                        row["strike"], row["expiration"])
        pnl = close_position(db_path, row["id"], price, "expired", config.get("costs"))
        if pnl is not None:
            print(f"[{row['ticker']}] EXPIRED position {row['id']}: settled "
                  f"@ ${price:.2f} (P&L ${pnl:+,.2f})")


def _catalyst_imminent(config: dict, now: datetime | None = None) -> bool:
    """True when a scheduled high-impact catalyst is within
    autopilot.close_before_catalyst_minutes from now (market tz). Drives the
    'don't hold into a catalyst' exit. Off when the knob is 0/unset."""
    window = config.get("autopilot", {}).get("close_before_catalyst_minutes", 0)
    if not window:
        return False
    tz_name = config["market_hours"].get("timezone", "America/New_York")
    now = now if now is not None else datetime.now(ZoneInfo(tz_name))
    catalysts_today = day_setup_mod.catalysts_for_date(
        config.get("market_catalysts", []), now.date(), tz_name)
    minutes = day_setup_mod.minutes_to_next_catalyst(catalysts_today, now, tz_name)
    return minutes is not None and 0 <= minutes <= window


def process_shadow_strategies(ticker: str, config: dict, db_path: str,
                              chain: market_data.OptionChainSnapshot | None,
                              signal, gamma_regime: str | None,
                              direction_streak: int = 1, entries: bool = True) -> None:
    """Runs every configured shadow strategy against this ticker's fresh signal:
    manages exits on their open virtual positions (same evaluate_exit machinery
    and honest bid-side fills as the real book), then considers one entry per
    strategy (ask-side fill, full audit of the reasoning at entry). Positions
    whose expiration has passed settle at intrinsic value (0.00 when OTM or
    when no final spot was recorded) - an unmanaged 0DTE isn't sold at a
    quote, and the shadow book stays honest about that."""
    # retired strategies only see their open positions out - no new entries;
    # agents trade a lab strategy's rules with their own money
    strategies = list(config.get("shadow_strategies", [])) + agent_strategies(config) + [
        dict(s, retired=True) for s in config.get("retired_shadow_strategies", [])]
    if not strategies:
        return

    tz = ZoneInfo(config["market_hours"].get("timezone", "America/New_York"))
    today = datetime.now(tz).date()
    minutes_to_close = minutes_to_market_close(config)
    minutes_since_open = minutes_since_market_open(config)
    open_rows = storage.get_open_shadow_positions(db_path, ticker)
    open_by_strategy = {}
    for row in open_rows:
        open_by_strategy.setdefault(row["strategy"], []).append(row)
    # the held contracts' raw quotes (opt-in research log); never blocks the exits below
    try:
        record_held_quotes(ticker, config, db_path, chain, open_rows)
    except Exception as exc:
        print(f"[{ticker}] held quote log failed: {exc}")

    for strategy in strategies:
        name = strategy.get("name")
        if not name:
            continue
        exit_cfg = strategy.get("exit", {})
        entry_cfg = strategy.get("entry", {})

        # --- exits on this strategy's open positions in this ticker ---------
        for row in open_by_strategy.get(name, []):
            if is_expired(config, row["expiration"]):
                price = expiry_settlement_price(config, db_path, ticker, row["option_type"],
                                                row["strike"], row["expiration"])
                storage.close_shadow_position(db_path, row["id"], price, "expired",
                                              config.get("costs"))
                print(f"[{ticker}] SHADOW {name}: position {row['id']} expired "
                      f"@ ${price:.2f}")
                continue
            current_price = market_data.find_contract_price(
                chain, row["option_type"], row["strike"], row["expiration"])
            if current_price is None:
                continue
            storage.update_shadow_price(db_path, row["id"], current_price)
            position = shadow_position_from_row(row, exit_cfg)
            position.max_price = max(position.max_price or current_price, current_price)
            reason = evaluate_exit(position, current_price,
                                   shadow_exit_score(entry_cfg, signal.composite_score),
                                   minutes_to_close, exit_cfg)
            # agents keep the autopilot's rule: never hold into a catalyst
            if not reason and strategy.get("agent") and _catalyst_imminent(config):
                reason = "catalyst"
            if reason:
                pnl = storage.close_shadow_position(
                    db_path, row["id"], current_price, reason, config.get("costs"),
                    exit_context(chain, row, minutes_since_open))
                if pnl is not None:
                    print(f"[{ticker}] SHADOW {name}: closed {row['id']} {reason} "
                          f"@ ${current_price:.2f} (P&L ${pnl:+,.2f})")

        # --- one possible entry per strategy per cycle -----------------------
        if (not entries or strategy.get("retired") or chain is None
                or not is_market_open(config)):
            continue

        # a strategy may be pinned to specific tickers (exits above still run for
        # any position it already holds, in case the pinning changed)
        only_tickers = entry_cfg.get("only_tickers")
        if only_tickers and ticker not in only_tickers:
            continue

        # ...and may trade ONE subscore instead of the blended composite, to test
        # a single signal on its own (the composite blends several signals,
        # which can dilute a good one). Confidence mirrors how the composite
        # derives it: |score| * 100.
        source = entry_cfg.get("signal_source")
        basis = entry_cfg.get("confidence_basis", "calibrated")
        rule = entry_cfg.get("direction_rule")
        if rule:
            # a null control: no signal, so no confidence to gate on either
            entry_direction = null_direction(rule, name, ticker, today.isoformat())
            entry_confidence = 100.0
        elif source:
            # a composite subscore, or one of the pre-registered morning signals
            score = signal.subscores_used.get(source)
            if score is None:
                score = (getattr(signal, "research_scores", None) or {}).get(source)
            if score is None:
                continue  # that signal had no data this cycle
            entry_direction = direction_from_score(score)
            entry_confidence = abs(score) * 100.0
        elif basis == "gate":
            # exactly what the real autopilot gates on
            entry_direction, entry_confidence = signal.direction, _gate(signal)
        elif basis == "lower_bound":
            # the band's 90% lower bound, independent of the live gate setting
            lower = getattr(signal, "lower_bound_confidence_pct", None)
            entry_direction = signal.direction
            entry_confidence = lower if lower is not None else signal.confidence_pct
        else:
            # the calibrated point estimate (every strategy predating the gate)
            entry_direction, entry_confidence = signal.direction, signal.confidence_pct

        # entry.only_on: fomc - trade only on a scheduled Fed decision day
        if entry_cfg.get("only_on") == "fomc" and not _is_fomc_day(config, today):
            continue

        has_open = any(row["expiration"] >= today.isoformat()
                       for row in open_by_strategy.get(name, []))
        option_type = should_shadow_enter(
            entry_cfg,
            entry_direction, entry_confidence,
            minutes_since_open, minutes_to_close,
            gamma_regime, signal.subscores_used,
            has_open,
            storage.count_shadow_entries_today(db_path, name, ticker, today.isoformat()),
            direction_streak,
        )
        if option_type is None:
            continue
        # entry.skip_quiet_premarket - stand aside on a ticker whose premarket
        # range was 2/3 of normal or less (pre-registered 2026-10-29); an
        # unknown range never blocks. Every lab entry logs the ratio.
        premarket_ratio = premarket.range_ratio(ticker, today, Path(db_path).parent)
        if (entry_cfg.get("skip_quiet_premarket")
                and premarket_lab.range_class(premarket_ratio) == "quiet"):
            print(f"[{ticker}] SHADOW {name}: stands aside - quiet premarket "
                  f"({premarket_ratio:.2f}x normal)")
            continue
        df = chain.calls if option_type == "call" else chain.puts
        # entry.strike: "atm" (default) or "itm1" - one listed strike deeper in
        # the money (the paired ITM-vs-ATM test pre-registered 2026-10-21)
        itm_steps = 1 if entry_cfg.get("strike") == "itm1" else 0
        contract = market_data.find_strike_contract(df, chain.spot, option_type, itm_steps)
        if contract is None:
            continue
        entry_price = market_data.contract_entry_price(contract)
        if entry_price is None:
            continue
        contracts = 1
        if strategy.get("agent"):
            contracts, blocker = agent_entry(config, db_path, strategy["agent"], entry_price)
            if not contracts:
                print(f"[{ticker}] AGENT {name} would enter, but stands down: {blocker}")
                continue
        entry_reason = {
            # what this strategy actually acted on (differs from the composite
            # when signal_source pins it to a single subscore)
            "signal_source": rule or source or "composite",
            "confidence_basis": "none" if rule else "raw" if source else basis,
            "direction": entry_direction,
            "confidence_pct": entry_confidence,
            "composite_score": signal.composite_score,
            "composite_confidence_pct": signal.confidence_pct,
            "gamma_regime": gamma_regime,
            "direction_streak": direction_streak,
            "minutes_since_open": round(minutes_since_open, 1),
            "subscores": signal.subscores_used,
            "strike_choice": entry_cfg.get("strike", "atm"),
            "premarket_ratio": round(premarket_ratio, 3) if premarket_ratio is not None else None,
            **entry_context(config, ticker, chain, contract, option_type, today),
        }
        sid = storage.open_shadow_position(
            db_path, name, ticker, option_type, float(contract["strike"]),
            chain.expiration, entry_price, entry_reason, contracts=contracts,
        )
        print(f"[{ticker}] {'AGENT' if strategy.get('agent') else 'SHADOW'} {name}: opened {sid} "
              f"{contracts}x {option_type} {contract['strike']:g} @ ${entry_price:.2f}")


def agent_entry(config: dict, db_path: str, agent: dict, entry_price: float,
                now: datetime | None = None) -> tuple[int, str | None]:
    """(contracts, None) an agent buys at entry_price, or (0, why not): the
    real autopilot's guard rails and sizing, on the agent's own money -
    calendar, catalyst stand-down, daily loss limit, risk per trade."""
    tz_name = config["market_hours"].get("timezone", "America/New_York")
    tz = ZoneInfo(tz_name)
    now = now if now is not None else datetime.now(tz)
    blocker = day_setup_mod.calendar_blocker(config, now.date())
    if blocker:
        return 0, blocker
    ap_cfg = config.get("autopilot", {})
    window = ap_cfg.get("no_entry_before_catalyst_minutes", 0)
    if window:
        minutes = day_setup_mod.minutes_to_next_catalyst(day_setup_mod.catalysts_for_date(
            config.get("market_catalysts", []), now.date(), tz_name), now, tz_name)
        if minutes is not None and 0 <= minutes <= window:
            return 0, f"a high-impact catalyst is {minutes:.0f} min away"
    start = agent.get("starting_balance", config.get("account", {}).get("starting_balance", 10000))
    book = agent_book(storage.get_strategy_shadow_positions(db_path, agent["name"]),
                      start, now.date(), tz)
    limit = agent.get("daily_loss_limit_pct", ap_cfg.get("daily_loss_limit_pct", 10))
    if limit and book["realized_today"] <= -limit / 100.0 * book["equity_at_open"]:
        return 0, f"daily loss limit ({limit:.0f}% of opening equity) hit"
    risk = agent.get("risk_per_trade_pct", ap_cfg.get("risk_per_trade_pct", 5))
    contracts = calculate_contracts(book["cash"], risk, entry_price)
    if not contracts:
        return 0, (f"${book['cash']:,.0f} cash can't buy one contract at ${entry_price:.2f} "
                   f"within {risk:.0f}% risk")
    return contracts, None


def _is_fomc_day(config: dict, day) -> bool:
    tz_name = config["market_hours"].get("timezone", "America/New_York")
    return any(c.get("label") == "FOMC" for c in day_setup_mod.catalysts_for_date(
        config.get("market_catalysts", []), day, tz_name))


# ticker -> (date, today's open), for the morning realized/implied ratio
_day_open_cache: dict[str, tuple[str, float]] = {}


def _day_open(ticker: str, today) -> float | None:
    cached = _day_open_cache.get(ticker)
    if cached is not None and cached[0] == today.isoformat():
        return cached[1]
    daily = market_data.get_daily_bars(ticker, period="1d")
    if daily is None or daily.empty or daily.index[-1].date() != today:
        return None
    value = float(daily["Open"].iloc[-1])
    _day_open_cache[ticker] = (today.isoformat(), value)
    return value


def entry_context(config: dict, ticker: str, chain, contract, option_type: str, today) -> dict:
    """What the market priced at a lab entry, logged with the trade so its
    result can be decomposed later (research.py labstats): the share price, the
    option's implied vol, the expected move for the rest of the day (ATM
    straddle), how far the morning had already moved against that expected
    move, and whether it's a Fed day. Best effort - a field it can't get is
    left out, and nothing here can block an entry."""
    out: dict = {}
    try:
        out["spot"] = chain.spot
        iv = market_data.contract_iv(chain, contract, option_type)
        if iv is not None:
            out["iv"] = round(iv, 4)
        move = market_data.implied_move_pct(chain, float(contract["strike"]))
        if move is not None:
            out["implied_move_pct"] = round(move, 4)
        day_open = _day_open(ticker, today)
        if day_open:
            out["morning_move_pct"] = round((chain.spot - day_open) / day_open * 100.0, 4)
            if move:
                out["morning_vs_implied"] = round(abs(out["morning_move_pct"]) / move, 3)
        tz_name = config["market_hours"].get("timezone", "America/New_York")
        out["fomc"] = any(c.get("label") == "FOMC" for c in day_setup_mod.catalysts_for_date(
            config.get("market_catalysts", []), today, tz_name))
    except Exception as exc:  # noqa: BLE001 - logging must never block a trade
        out["context_error"] = str(exc)[:120]
    return out


def exit_context(chain, row, minutes_since_open: float) -> dict | None:
    """The share price and the held contract's implied vol at a lab exit."""
    try:
        held = market_data.find_contract_row(chain, row["option_type"], row["strike"],
                                             row["expiration"])
        iv = market_data.contract_iv(chain, held, row["option_type"]) if held is not None else None
        return {"spot": chain.spot, "iv": round(iv, 4) if iv is not None else None,
                "minutes_since_open": round(minutes_since_open, 1)}
    except Exception:  # noqa: BLE001
        return None


def manage_untracked_shadow_positions(config: dict, db_path: str) -> None:
    """Exits for shadow positions on a ticker that's no longer tracked (dropped
    from config['tickers'] while they were open) - priced from its own chain,
    by the same rules, until they close. Never opens anything there. Without
    this they'd sit 'open' forever, since nothing polls that ticker any more."""
    tracked = set(config["tickers"]) | {c["ticker"] for c in autopilot_copy.copies(config)}
    for ticker in sorted({row["ticker"] for row in storage.get_open_shadow_positions(db_path)}
                         - tracked):
        try:
            chain = market_data.get_option_chain(ticker)
            # no live signal for it: reversal exits can't fire (score None)
            process_shadow_strategies(ticker, config, db_path, chain,
                                      SimpleNamespace(composite_score=None), None, entries=False)
        except Exception as exc:
            print(f"[{ticker}] untracked shadow exits failed: {exc}")


def settle_autopilot_copies(config: dict, db_path: str) -> None:
    """Closes a copy's trade that outlived its session, at its settlement value."""
    for copy in autopilot_copy.copies(config):
        try:
            for row in storage.get_strategy_shadow_positions(db_path, copy["name"]):
                if row["status"] != "open" or not is_expired(config, row["expiration"]):
                    continue
                price = expiry_settlement_price(config, db_path, row["ticker"], row["option_type"],
                                                row["strike"], row["expiration"])
                storage.close_shadow_position(db_path, row["id"], price, "expired", config.get("costs"))
                print(f"[{row['ticker']}] COPY {copy['name']}: position {row['id']} expired @ ${price:.2f}")
        except Exception as exc:
            print(f"autopilot copy {copy['name']}: settlement failed: {exc}")


def run_autopilot_copies(candidates: list, config: dict, db_path: str) -> None:
    """The autopilot copies' cycle, after the autopilot has acted. A failure here
    is logged and never reaches the autopilot or the lab."""
    settle_autopilot_copies(config, db_path)
    signals = {ticker: signal for ticker, signal, _chain in candidates}
    for copy in autopilot_copy.copies(config):
        try:
            _run_autopilot_copy(copy, signals.get(copy["signal_from"]), config, db_path)
        except Exception as exc:
            print(f"autopilot copy {copy['name']} failed: {exc}")


def _run_autopilot_copy(copy: dict, signal, config: dict, db_path: str) -> None:
    if not is_market_open(config):
        return
    name, ticker = copy["name"], copy["ticker"]
    tz = ZoneInfo(config["market_hours"].get("timezone", "America/New_York"))
    now = datetime.now(tz)
    since_open, to_close = minutes_since_market_open(config), minutes_to_market_close(config)
    rows = storage.get_strategy_shadow_positions(db_path, name)
    if not autopilot_copy.wants_chain(rows, config, copy, since_open, now, tz):
        return
    chain = market_data.get_option_chain(ticker)
    if chain is None:
        print(f"[{ticker}] COPY {name}: no option chain this cycle")
        return
    same_day = chain.expiration == now.date().isoformat()
    if same_day:            # the web API reads these: a fresh one means it can trade today
        record_quote_snapshot(ticker, config, db_path, chain)

    for row in rows:
        if row["status"] != "open":
            continue
        price = market_data.find_contract_price(chain, row["option_type"], row["strike"], row["expiration"])
        if price is None:
            continue
        storage.update_shadow_price(db_path, row["id"], price)
        held = autopilot_copy.position(row, config, copy)
        held.max_price = max(held.max_price or price, price)
        reason = evaluate_exit(held, price, None, to_close, config["exit_rules"])
        if reason not in AUTO_CLOSE_REASONS | AUTO_FORCE_REASONS:
            reason = "catalyst" if _catalyst_imminent(config) else None
        if reason:
            pnl = storage.close_shadow_position(db_path, row["id"], price, reason, config.get("costs"),
                                                exit_context(chain, row, since_open))
            if pnl is not None:
                print(f"[{ticker}] COPY {name}: closed {row['id']} {reason} @ ${price:.2f} (P&L ${pnl:+,.2f})")

    if signal is None:
        return
    contract, entry_price = _atm_entry(chain, signal.direction)
    catalysts = day_setup_mod.catalysts_for_date(config.get("market_catalysts", []), now.date(), tz.key)
    intent = autopilot_copy.decide(
        copy, config, storage.get_strategy_shadow_positions(db_path, name),
        direction=signal.direction, confidence_pct=_gate(signal),
        gamma_regime=storage.get_latest_signal(db_path, copy["signal_from"])["gamma_regime"],
        minutes_since_open=since_open, minutes_to_close=to_close,
        minutes_to_catalyst=day_setup_mod.minutes_to_next_catalyst(catalysts, now, tz.key), now=now, tz=tz,
        enabled=storage.get_bot_enabled(db_path, name),
        stand_down=(day_setup_mod.calendar_blocker(config, now.date())
                    or (None if same_day else f"no {ticker} options expire today")),
        entry_price=entry_price)
    if not intent.would_enter:
        print(f"[{ticker}] COPY {name}: {intent.lean or 'neutral'} {intent.confidence_pct:.0f}% ({intent.blocker})")
        return
    if contract is None or entry_price is None:
        print(f"[{ticker}] COPY {name} would enter, but there's no usable ATM {intent.lean} quote this cycle")
        return
    cash = agent_book(storage.get_strategy_shadow_positions(db_path, name), copy["starting_balance"],
                      now.date(), tz)["cash"]
    contracts = calculate_contracts(cash, autopilot_copy.rules(config, copy).get("risk_per_trade_pct", 5), entry_price)
    if contracts <= 0:
        return
    bid, ask, _mid, spread_pct = market_data.contract_quote(contract, raw=True)
    sid = storage.open_shadow_position(
        db_path, name, ticker, intent.lean, float(contract["strike"]), chain.expiration, entry_price,
        {"signal_from": copy["signal_from"], "direction": signal.direction,
         "confidence_pct": _gate(signal), "composite_score": signal.composite_score,
         "minutes_since_open": round(since_open, 1), "bid": bid, "ask": ask, "spread_pct": spread_pct,
         **entry_context(config, ticker, chain, contract, intent.lean, now.date())},
        contracts=contracts)
    print(f"[{ticker}] COPY {name}: opened {sid} {contracts}x {intent.lean} {contract['strike']:g} @ ${entry_price:.2f}")


def share_clock(config: dict, now: datetime | None = None) -> shares_bot.Clock:
    """The market calendar as the shares bot needs it."""
    tz = ZoneInfo(config["market_hours"].get("timezone", "America/New_York"))
    now = (now or datetime.now(tz)).astimezone(tz)
    today = now.date()
    half_days = frozenset(date.fromisoformat(str(d)) for d in config.get("market_half_days", []))
    return shares_bot.Clock(today=today, minutes=minutes_since_market_open(config, now),
                            trading_day=_is_trading_day(config, today), half_day=today in half_days,
                            previous_session=last_completed_session(config, now), half_days=half_days)


def step_share_bots(config: dict, db_path: str) -> None:
    try:
        shares_bot.step(config, db_path, share_clock(config))
    except Exception as exc:
        print(f"shares bot failed: {exc}")


def run_once(config: dict, db_path: str) -> None:
    step_share_bots(config, db_path)        # first: its checks are timed to the minute

    # The VIX complex, market-wide, once per cycle - this is what lets
    # volatility_regime be scored against its own normal instead of a guess.
    try:
        vix = market_data.get_vix_term_structure()
        if vix is not None:
            storage.insert_vix_snapshot(db_path, vix["vix"], vix["vix9d"], vix["vvix"])
    except Exception as exc:
        print(f"vix snapshot failed: {exc}")

    try:
        settle_expired_positions(config, db_path)
    except Exception as exc:
        print(f"expiry settlement failed: {exc}")

    candidates = []
    for ticker in config["tickers"]:
        # one ticker's bad data (a None frame, a missing column) must not take
        # down the whole cycle - it used to crash the worker outright
        try:
            result = poll_ticker(ticker, config, db_path)
        except Exception:
            import traceback
            print(f"[{ticker}] poll failed, skipping this cycle:")
            traceback.print_exc(file=sys.stdout)
            continue
        if result is not None:
            signal, chain = result
            candidates.append((ticker, signal, chain))
    maybe_auto_enter_best(candidates, config, db_path)
    manage_untracked_shadow_positions(config, db_path)
    run_autopilot_copies(candidates, config, db_path)


def run_premarket_setup(config: dict, db_path: str) -> None:
    """Once per trading day before the open: per ticker, assemble the overnight
    gap, prior-day/overnight levels, today's catalysts, and an opening bias, and
    store it (day_setups). Idempotent - skips a ticker whose setup for today
    already exists. Per-ticker try/except so one bad fetch can't abort the pass;
    every fetch degrades to None (a partial setup is still useful)."""
    tz = ZoneInfo(config["market_hours"].get("timezone", "America/New_York"))
    today = datetime.now(tz).date()
    scale = config.get("premarket", {}).get("gap_bias_scale_pct", 0.5)
    catalysts_today = day_setup_mod.catalysts_for_date(
        config.get("market_catalysts", []), today,
        config["market_hours"].get("timezone", "America/New_York"))

    for ticker in config["tickers"]:
        if storage.get_day_setup(db_path, ticker, today.isoformat()) is not None:
            continue
        try:
            # Everything comes from the TICKER's own data, all in its own price
            # units. The old code sourced the overnight quote and range from an
            # index-futures proxy (QQQ->NQ=F etc.) but compared/stored them
            # against the ETF's own close: gap came out at +4023% (28,727 vs
            # 696.7) and the overnight range was NASDAQ-100 index levels (~28,879)
            # drawn on a ~696 QQQ chart, squashing the price line flat.
            premarket_quote = market_data.get_premarket_quote(ticker)
            prior_high = prior_low = prior_close = None
            daily = market_data.get_daily_bars(ticker, period="5d")
            if daily is not None and not daily.empty:
                prior = daily.iloc[-1]  # last completed daily bar (yesterday)
                prior_high, prior_low, prior_close = (
                    float(prior["High"]), float(prior["Low"]), float(prior["Close"]))
            overnight = market_data.get_overnight_range(ticker)
            overnight_high, overnight_low = overnight if overnight else (None, None)

            gap = day_setup_mod.gap_pct(premarket_quote, prior_close)
            # fold an earnings-today flag into the catalyst list (ETFs have no
            # earnings, so get_next_earnings_date returns None for them)
            ticker_catalysts = list(catalysts_today)
            earnings = market_data.get_next_earnings_date(ticker)
            if earnings == today.isoformat():
                ticker_catalysts.append(
                    {"time": None, "label": f"{ticker} earnings", "impact": "high"})

            setup = day_setup_mod.build_day_setup(
                ticker, gap, prior_high, prior_low, prior_close,
                overnight_high, overnight_low, ticker_catalysts, scale_pct=scale,
            )
            storage.set_day_setup(db_path, ticker, today.isoformat(), setup)
            gap_txt = f"{gap:+.2f}%" if gap is not None else "n/a"
            print(f"[{ticker}] day setup: gap {gap_txt}, "
                  f"prior close {prior_close if prior_close is not None else 'n/a'}, "
                  f"{len(ticker_catalysts)} catalyst(s)")
        except Exception as exc:
            print(f"[{ticker}] pre-market setup failed: {exc}")


def run_daily_calibration(config: dict, db_path: str) -> None:
    """Once per trading SESSION, after its close: per ticker, nudge weights
    toward the accuracy-based suggestion, add/remove signal inversions, and
    refresh the confidence map. Decisions come from accuracy.plan_calibration
    (pure); this function does the I/O and audit logging.

    Idempotent via last_run_date, which records the session calibrated - not
    the calendar day. Keyed by calendar day it re-ran every weekend day and
    holiday on unchanged data, compounding the same weight nudge 3x a weekend."""
    if not storage.get_calibration_enabled(db_path):
        return
    tz = ZoneInfo(config["market_hours"].get("timezone", "America/New_York"))
    today = datetime.now(tz).date()
    session = last_completed_session(config)
    if storage.get_last_calibration_date(db_path) == session.isoformat():
        return

    cal = config.get("calibration", {})
    cal_cfg = {
        "learning_rate": cal.get("learning_rate", 0.25),
        "inversion_cooldown_days": cal.get("inversion_cooldown_days", 5),
        "confidence_min_graded": cal.get("confidence_min_graded", 20),
        "weight_min_graded": config.get("weight_suggestion_min_graded", 10),
        "inversion_min_graded": config.get("weight_suggestion_min_graded", 10),
        "inversion_max_accuracy_pct": 40.0,
        "horizon_minutes": config.get("accuracy_horizon_minutes", 30),
        "composite_since": accuracy.composite_start(config),
    }
    all_events = storage.get_calibration_events(db_path, limit=500)
    window_start = accuracy.history_window_start(config).isoformat()

    for ticker in config["tickers"]:
        try:
            history = accuracy.history_snapshots(
                storage.get_signal_history(db_path, ticker, since=window_start))
            current_weights = storage.effective_weights(db_path, config, ticker)
            recent_events = [
                {"kind": row["kind"], "detail": json.loads(row["detail_json"]),
                 "created_at": row["created_at"]}
                for row in all_events if row["ticker"] == ticker
            ]
            actions = accuracy.plan_calibration(
                ticker, history, current_weights,
                storage.effective_inversions(db_path, config, ticker),
                recent_events, cal_cfg, today,
            )
            for action in actions:
                if action["kind"] == "weights":
                    storage.set_weight_overrides(db_path, ticker, action["new"])
                    storage.log_calibration_event(db_path, ticker, "weights_nudged",
                                                  {"old": action["old"], "new": action["new"]})
                elif action["kind"] == "invert":
                    storage.add_inversion(db_path, ticker, action["category"])
                    storage.log_calibration_event(db_path, ticker, "inversion_added",
                                                  {"category": action["category"],
                                                   "accuracy_pct": action["accuracy_pct"]})
                elif action["kind"] == "uninvert":
                    # only DB-managed (auto-added) inversions are removable;
                    # manual config ones stay the user's call
                    if action["category"] in storage.get_inversions(db_path, ticker):
                        storage.remove_inversion(db_path, ticker, action["category"])
                        storage.log_calibration_event(db_path, ticker, "inversion_removed",
                                                      {"category": action["category"],
                                                       "accuracy_pct": action["accuracy_pct"]})
                elif action["kind"] == "confidence_map":
                    storage.set_confidence_bands(db_path, ticker, action["bands"])
                    storage.log_calibration_event(db_path, ticker, "confidence_map_updated",
                                                  {"bands": action["bands"]})
            if actions:
                print(f"[{ticker}] calibration: {len(actions)} adjustment(s) applied")
        except Exception as exc:
            print(f"[{ticker}] calibration failed: {exc}")

    storage.set_last_calibration_date(db_path, session.isoformat())


def maybe_disarm_day_session(config: dict, db_path: str) -> None:
    """When a day-session's armed date is in the past (market tz), switch
    auto-pilot back off and log a one-line summary of that day's auto trades."""
    mode, armed_date = storage.get_autopilot_state(db_path)
    if mode != "day" or not armed_date:
        return
    tz = ZoneInfo(config["market_hours"].get("timezone", "America/New_York"))
    if datetime.now(tz).date().isoformat() <= armed_date:
        return  # still armed for today or a future day

    storage.set_autopilot_state(db_path, "off")
    auto_closed = [
        row for row in storage.get_closed_positions(db_path)
        if row["opened_by"] == "auto" and row["exit_time"]
        and datetime.fromisoformat(row["exit_time"]).astimezone(tz).date().isoformat() == armed_date
    ]
    total_pnl = sum(row["pnl"] or 0.0 for row in auto_closed)
    print(f"day session {armed_date} ended: {len(auto_closed)} auto trade(s), "
          f"realized P&L ${total_pnl:+,.2f} - auto-pilot disarmed")


def publish_poll_interval(config: dict, db_path: str) -> int:
    """Records the cadence this worker runs at (config poll_interval_seconds)
    in the database, where the web UI reads it for staleness checks and streak
    labels - so the UI always describes the RUNNING worker. Returns it.

    Config is the only source: the web API and the old dashboard used to force
    60 s into this row themselves, which left settings.yaml's value dead."""
    seconds = poll_interval_seconds(config)
    storage.ensure_worker_settings(db_path, seconds)
    storage.set_poll_interval_seconds(db_path, seconds)
    return seconds


def run_loop(config: dict, db_path: str) -> None:
    pid = os.getpid()
    poll_seconds = publish_poll_interval(config, db_path)
    print(f"polling every {poll_seconds}s")
    tz = ZoneInfo(config["market_hours"].get("timezone", "America/New_York"))
    for entry in day_setup_mod.calendar_coverage(config, datetime.now(tz).date()):
        print(f"CALENDAR {entry['status'].upper()}: {entry['message']}")
    while True:
        if is_market_open(config):
            run_once(config, db_path)
            note = "polled"
        else:
            print("market closed, sleeping")
            note = "market closed"
            step_share_bots(config, db_path)    # closes the day's positions at the bell's price
            try:
                maybe_disarm_day_session(config, db_path)
            except Exception as exc:
                print(f"day-session disarm check failed: {exc}")
            # settle anything left open past its expiration's closing bell
            try:
                settle_expired_positions(config, db_path)
            except Exception as exc:
                print(f"expiry settlement failed: {exc}")
            settle_autopilot_copies(config, db_path)
            # self-calibration - once per completed session, via last_run_date
            try:
                run_daily_calibration(config, db_path)
            except Exception as exc:
                print(f"calibration pass failed: {exc}")
            # pre-market day-setup pass - only in the window before the open,
            # idempotent per ticker/day
            try:
                if _in_premarket_window(config):
                    run_premarket_setup(config, db_path)
            except Exception as exc:
                print(f"pre-market setup failed: {exc}")
            # daily off-hours backup - idempotent, skips if today's file exists
            try:
                storage.backup_db(db_path, backup_dir(config))
            except Exception as exc:
                print(f"backup failed: {exc}")
        # heartbeat every cycle (open or closed) so the dashboard can tell a
        # live worker from a dead one - a silent outage cost ~2 weeks of data
        try:
            storage.record_heartbeat(db_path, pid, note)
        except Exception as exc:
            print(f"heartbeat failed: {exc}")
        time.sleep(poll_seconds)


LOG_PATH = Path(__file__).resolve().parent / "worker.log"
LOG_MAX_BYTES = 5 * 1024 * 1024


class LogTee:
    """Stands in for sys.stdout/sys.stderr in the long-running worker: every
    line goes to worker.log with a market-time timestamp, and to the console
    too when there is one.

    It replaces a redirect that only kicked in when stdout was NOT a terminal.
    Task Scheduler gives python.exe a hidden console (a conhost child), so
    isatty() was True, the redirect never happened, and worker.log stayed silent
    from 2026-09-15 - every print went to a console nobody could see.

    Rotates to worker.log.old past max_bytes while running (not just at start).
    A failed write (OneDrive briefly holding the file, a full disk) is dropped,
    never raised - logging must not be what takes the worker down."""

    def __init__(self, path: Path, console=None, tz_name: str = "America/New_York",
                 max_bytes: int = LOG_MAX_BYTES):
        self.path = Path(path)
        self.console = console
        self.tz = ZoneInfo(tz_name)
        self.max_bytes = max_bytes
        self.encoding = "utf-8"
        self._pending = ""
        self._handle = None

    def _open(self):
        """The log handle, rotated first if the file has outgrown max_bytes - so
        worker.log always holds the newest lines."""
        if self._handle is None:
            self._handle = open(self.path, "a", encoding="utf-8")
        if self._handle.tell() > self.max_bytes:
            self._handle.close()
            self._handle = None
            os.replace(self.path, self.path.with_name(self.path.name + ".old"))
            self._handle = open(self.path, "a", encoding="utf-8")
        return self._handle

    def write(self, text: str) -> int:
        if self.console is not None:
            try:
                self.console.write(text)
            except Exception:  # noqa: BLE001 - a broken console must not stop logging
                pass
        self._pending += text
        *lines, self._pending = self._pending.split("\n")
        if lines:
            stamp = datetime.now(self.tz).strftime("%Y-%m-%d %H:%M:%S ET")
            try:
                handle = self._open()
                handle.write("".join(f"{stamp} | {line}\n" for line in lines))
                handle.flush()
            except OSError:
                self._handle = None     # retry with a fresh handle next time
        return len(text)

    def flush(self) -> None:
        if self.console is not None:
            try:
                self.console.flush()
            except Exception:  # noqa: BLE001
                pass

    def isatty(self) -> bool:
        return False


def _setup_file_logging(config: dict) -> None:
    """The long-running worker always logs to worker.log (timestamped), echoing
    to the console when one exists. See LogTee for why it no longer checks
    isatty(). Also replaces the old run_worker.bat redirect, so the task can run
    python.exe directly and Task Scheduler can stop it cleanly."""
    tz_name = config["market_hours"].get("timezone", "America/New_York")
    # ONE tee for both streams: two handles on the same file would block each
    # other's rotation on Windows (a file open elsewhere can't be renamed)
    tee = LogTee(LOG_PATH, sys.stdout, tz_name)
    sys.stdout = tee
    sys.stderr = tee


def main() -> None:
    parser = argparse.ArgumentParser()
    parser.add_argument("--once", action="store_true", help="run a single poll cycle and exit")
    args = parser.parse_args()

    config = load_settings()
    if not args.once:
        _setup_file_logging(config)
    db_path = database_path(config)
    try:
        check_database_location(db_path)
    except DatabaseNotMigrated as exc:
        print(f"refusing to start: {exc}")
        sys.exit(2)
    storage.init_db(db_path)
    storage.ensure_account(db_path, config["account"]["starting_balance"])
    storage.ensure_worker_settings(db_path, poll_interval_seconds(config))
    storage.ensure_autopilot(db_path, default_enabled=True)  # continuous by default
    storage.ensure_calibration(db_path)  # auto-calibration on by default (dashboard toggle)

    if args.once:
        run_once(config, db_path)
        return

    # Refuse to start if another worker is already polling. Two workers racing
    # is how bad pre-market data kept getting regenerated and how snapshots got
    # written twice - the second instance must exit, not run alongside. The
    # socket is held in a local so it lives as long as the process.
    try:
        _lock = single_instance.acquire()  # noqa: F841 - held for process lifetime
    except single_instance.AlreadyRunning as exc:
        print(f"another 0DTE worker is already running - exiting. ({exc})")
        sys.exit(0)
    print(f"worker started (pid {os.getpid()}) - holding single-instance lock")
    try:
        run_loop(config, db_path)
    except Exception:
        # The stdout->worker.log redirect does not reach disk under the S4U
        # no-console scheduled task, so a crash there leaves no trace. Capture the
        # traceback with a fresh, flushed file handle (works regardless of stdout
        # state), then re-raise so Task Scheduler RestartOnFailure still fires.
        import traceback
        try:
            crash = Path(__file__).resolve().parent / "worker_crash.log"
            with open(crash, "a", encoding="utf-8") as fh:
                fh.write("\n===== CRASH " + datetime.now().isoformat()
                         + " pid " + str(os.getpid()) + " =====\n")
                traceback.print_exc(file=fh)
        except Exception:
            pass
        raise


if __name__ == "__main__":
    main()
