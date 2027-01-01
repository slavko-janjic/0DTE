"""Signal research lab CLI - does a signal improve the autopilot's 10:00 trade?

    python research.py calibrate          # option-price model, from the app's own records
    python research.py validate-label     # does the simulated trade match real shadow trades?
    python research.py fetch              # download / update SPY+QQQ minute bars (Alpaca keys)
    python research.py run [--report SIGNAL_RESEARCH.md]
    python research.py intraday [--report PATH]   # later decision times + weekday/event slices
    python research.py oos [--since DATE] [--no-fetch] [--push]   # the passed signals on new data only
    python research.py labstats [--since DATE]   # what moved the lab's trades: share, time, vol, costs
    python research.py shares [--report PATH]    # the morning signals on the share itself, no option
    python research.py fetch --premarket         # download / update the 04:00-09:30 bars
    python research.py premarket [--report PATH] # does the premarket say anything the open doesn't?
    python research.py fetch --options           # real 0DTE option minute bars (Alpaca, Feb 2024 on)
    python research.py calibrate-options         # half-spreads for the real-price replay
    python research.py realprice [--report PATH] # the 12 pre-registered real-price tests
    python research.py fillgap [--since DATE] [--no-fetch] [--report PATH]
    python research.py emashort [--fetch] [--report PATH]  # the 200-EMA short-0DTE replay (pre-registered)
                                                 # the lab's fills vs real option trades

Spec: docs/superpowers/specs/2026-10-19-signal-research-lab-design.md.
Reads the live database read-only. `fetch` and `calibrate` write only to the
history cache beside the database (<data dir>/history), never to the database.
"""
import argparse
import json
import random
import sqlite3
import math
import statistics
from collections import defaultdict
from datetime import date, datetime, timedelta
from pathlib import Path
from zoneinfo import ZoneInfo

from analytics import (all_day_shares, ema_short, fill_gap, intraday_lab, learned_morning, option_replay, option_sim,
                       premarket_lab, session_lab, share_lab, strong_morning)
from paper_trading.costs import round_trip_fees
from config import database_path, load_settings
from data import history, option_history
from signals import morning

TICKERS = ("SPY", "QQQ")
ET = ZoneInfo("America/New_York")
QUOTE_LAG_MINUTES = 15          # Yahoo option quotes trail the share price (measured below)
CALIBRATION_FILE = "calibration.json"


def _paths(config: dict) -> tuple[str, Path]:
    db = database_path(config)
    return db, history.history_dir(Path(db).parent)


def _connect_ro(db: str) -> sqlite3.Connection:
    con = sqlite3.connect(f"file:{Path(db).as_posix()}?mode=ro", uri=True)
    con.row_factory = sqlite3.Row
    return con


def _moment(ts: str) -> tuple[date, float]:
    """(market date, minutes since the 09:30 open) for an ISO timestamp."""
    local = datetime.fromisoformat(ts).astimezone(ET)
    return local.date(), local.hour * 60 + local.minute + local.second / 60 - (9 * 60 + 30)


def _spot_paths(con: sqlite3.Connection) -> dict:
    """{(ticker, day): {minute: spot}} from the worker's per-poll snapshots."""
    paths: dict = defaultdict(dict)
    for row in con.execute("SELECT ticker, timestamp, spot_price FROM signal_snapshots "
                           "WHERE ticker IN ('SPY','QQQ') AND spot_price IS NOT NULL"):
        day, minute = _moment(row["timestamp"])
        if 0 <= minute <= option_sim.SESSION_MINUTES:
            paths[(row["ticker"], day)][int(minute)] = row["spot_price"]
    return paths


def _vix_open(cache: Path) -> dict:
    vix = history.load_vix(cache)
    if not vix:
        history.update_vix(cache)
        vix = history.load_vix(cache)
    return {d: o for d, (o, _) in vix.items()}


def _lag_profile(con: sqlite3.Connection, paths: dict, ticker: str) -> list[tuple[int, float, int]]:
    """Correlation of 1-minute option-quote changes with the share-price change
    `lag` minutes earlier. The peak is the quote delay."""
    quotes = con.execute("SELECT timestamp, strike, mid FROM quote_snapshots WHERE ticker=? "
                         "AND mid IS NOT NULL ORDER BY timestamp", (ticker,)).fetchall()
    pairs = []
    for a, b in zip(quotes, quotes[1:]):
        (da, ma), (db_, mb) = _moment(a["timestamp"]), _moment(b["timestamp"])
        if da == db_ and a["strike"] == b["strike"] and 0.5 <= mb - ma <= 2.5:
            pairs.append((da, int(ma), int(mb), b["mid"] - a["mid"]))
    out = []
    for lag in (0, 5, 10, 14, 15, 16, 20):
        xs, ys = [], []
        for day, m0, m1, dmid in pairs:
            path = paths.get((ticker, day), {})
            s0, s1 = option_sim.spot_at(path, m0 - lag, 2), option_sim.spot_at(path, m1 - lag, 2)
            if s0 is not None and s1 is not None:
                xs.append(s1 - s0)
                ys.append(dmid)
        if len(xs) > 50:
            out.append((lag, statistics.correlation(xs, ys), len(xs)))
    return out


def cmd_calibrate(config: dict) -> None:
    db, cache = _paths(config)
    con = _connect_ro(db)
    paths = _spot_paths(con)
    vix_open = _vix_open(cache)
    half_days = {date.fromisoformat(d) for d in config.get("market_half_days", [])}
    print("Option-quote delay (correlation of quote changes with the share-price change "
          "N minutes earlier):")
    result = {"lag_minutes": QUOTE_LAG_MINUTES, "k": {}, "half_spread": {}, "samples": {},
              "created": date.today().isoformat()}
    for ticker in TICKERS:
        profile = _lag_profile(con, paths, ticker)
        print(f"  {ticker}: " + "  ".join(f"{lag}m {r:+.2f}" for lag, r, _ in profile))
        ratios, spreads = [], []
        for row in con.execute("SELECT timestamp, strike, bid, ask, mid FROM quote_snapshots "
                               "WHERE ticker=? AND mid IS NOT NULL AND minutes_since_open >= 30 "
                               "AND minutes_since_open < 36", (ticker,)):
            day, minute = _moment(row["timestamp"])
            if day in half_days or day not in vix_open:
                continue
            seen = minute - QUOTE_LAG_MINUTES        # the moment the quote actually reflects
            spot = option_sim.spot_at(paths.get((ticker, day), {}), int(seen), 2)
            if spot is None:
                continue
            iv = option_sim.implied_vol(row["mid"], spot, row["strike"],
                                        option_sim.years_to_close(seen), "call")
            if iv is not None:
                ratios.append(iv / (vix_open[day] / 100.0))
            if row["bid"] and row["ask"] and row["ask"] >= row["bid"]:
                spreads.append(row["ask"] - row["bid"])
        if not ratios:
            print(f"  {ticker}: no usable quotes - can't calibrate")
            continue
        quartiles = statistics.quantiles(ratios, n=4)
        result["k"][ticker] = statistics.median(ratios)
        # mean, not median: QQQ is 1 cent 82% of the time but the mean is ~1.35c,
        # and costs are paid on average (deep-dive report, 2026-10-20)
        result["half_spread"][ticker] = statistics.fmean(spreads) / 2 if spreads else 0.0
        result["samples"][ticker] = len(ratios)
        print(f"  {ticker}: 0DTE implied vol at 10:00 = {result['k'][ticker]:.2f} x VIX "
              f"(middle half {quartiles[0]:.2f}-{quartiles[2]:.2f}, {len(ratios)} quotes); "
              f"typical spread ${2 * result['half_spread'][ticker]:.3f}")
    cache.mkdir(parents=True, exist_ok=True)
    (cache / CALIBRATION_FILE).write_text(json.dumps(result, indent=2), encoding="utf-8")
    print(f"Saved {cache / CALIBRATION_FILE}")


def _load_calibration(cache: Path) -> dict:
    path = cache / CALIBRATION_FILE
    if not path.exists():
        raise SystemExit("No calibration yet - run: python research.py calibrate")
    return json.loads(path.read_text(encoding="utf-8"))


def _exit_class(reason: str) -> str:
    return {"profit_target": "target", "stop_loss": "stop"}.get(reason, "other")


def validate_trades(config: dict, con: sqlite3.Connection, paths: dict, vix_open: dict,
                    calibration: dict) -> list[dict]:
    """Every closed SPY/QQQ shadow trade the simulator can replay, with the
    simulated result at the app's 15-minute quote delay and at none."""
    exits = {s["name"]: s.get("exit", {}) for s in config.get("shadow_strategies", [])}
    out = []
    for row in con.execute("SELECT * FROM shadow_positions WHERE ticker IN ('SPY','QQQ') "
                           "AND status='closed' AND pnl_pct IS NOT NULL"):
        exit_cfg = exits.get(row["strategy"])
        if exit_cfg is None or row["exit_reason"] == "signal_reversal":
            continue
        day, minute = _moment(row["entry_time"])
        if row["expiration"] != day.isoformat() or day not in vix_open:
            continue
        k = calibration["k"].get(row["ticker"])
        path = paths.get((row["ticker"], day))
        if not k or not path:
            continue
        sigma = k * vix_open[day] / 100.0
        half = calibration["half_spread"].get(row["ticker"], 0.0)
        sims = {}
        for lag in (QUOTE_LAG_MINUTES, 0):
            sims[lag] = option_sim.simulate_trade(path, int(minute), row["strike"],
                                                  row["option_type"], sigma, exit_cfg,
                                                  half_spread=half, lag_minutes=lag)
        if any(s is None for s in sims.values()):
            continue
        out.append({"strategy": row["strategy"], "real_ret": row["pnl_pct"],
                    "real_exit": _exit_class(row["exit_reason"]), "real_entry": row["entry_price"],
                    "sim": sims})
    return out


def cmd_validate(config: dict) -> bool:
    db, cache = _paths(config)
    con = _connect_ro(db)
    calibration = _load_calibration(cache)
    trades = validate_trades(config, con, _spot_paths(con), _vix_open(cache), calibration)
    if not trades:
        print("No replayable shadow trades.")
        return False
    print(f"Replayed {len(trades)} closed SPY/QQQ shadow trades "
          f"(reversal exits excluded).")
    real = [t["real_ret"] for t in trades]
    verdict = False
    for lag, label in ((QUOTE_LAG_MINUTES, "as the app priced it (15-min quote delay)"),
                       (0, "real-time pricing")):
        sims = [t["sim"][lag] for t in trades]
        match = sum(1 for t, s in zip(trades, sims) if _exit_class(s.exit_reason) == t["real_exit"])
        mean_sim = statistics.fmean(s.ret_pct for s in sims)
        entry_err = statistics.median(abs(s.entry_price - t["real_entry"]) / t["real_entry"] * 100
                                      for t, s in zip(trades, sims))
        corr = statistics.correlation(real, [s.ret_pct for s in sims])
        print(f"\n  {label}:")
        print(f"    exit matches real (target/stop/other): {match}/{len(trades)} "
              f"= {match / len(trades):.0%}")
        print(f"    mean return: simulated {mean_sim:+.1f}%  vs real {statistics.fmean(real):+.1f}%"
              f"   (correlation {corr:+.2f})")
        print(f"    entry price: median error {entry_err:.0f}%")
        if lag == QUOTE_LAG_MINUTES:
            verdict = (match / len(trades) >= 0.75
                       and abs(mean_sim - statistics.fmean(real)) <= 5.0)
    print("\n  per strategy - mean return per trade: real | simulated with the delay | "
          "simulated in real time:")
    by_strategy = defaultdict(list)
    for t in trades:
        by_strategy[t["strategy"]].append(t)
    for name, rows in sorted(by_strategy.items(),
                             key=lambda kv: -statistics.fmean(t["real_ret"] for t in kv[1])):
        if len(rows) < 10:
            continue
        print(f"    {name:20s} n={len(rows):3d}  {statistics.fmean(t['real_ret'] for t in rows):+6.1f}% | "
              f"{statistics.fmean(t['sim'][QUOTE_LAG_MINUTES].ret_pct for t in rows):+6.1f}% | "
              f"{statistics.fmean(t['sim'][0].ret_pct for t in rows):+6.1f}%")
    print(f"\nLabel check: {'PASS' if verdict else 'FAIL'} "
          f"(needs >= 75% exit match and mean within 5 points, at the app's quote delay)")
    return verdict


def cmd_fetch(config: dict, premarket: bool = False) -> None:
    db, cache = _paths(config)
    keys = history.load_keys(Path(db).parent)
    if premarket:
        target = history.premarket_dir(cache)
        print(f"Fetching premarket 1-minute bars into {target}")
        for ticker in TICKERS:
            history.update_cache(target, ticker, keys, date.today() - timedelta(days=1),
                                 keep=history.premarket_hours)
        return
    print(f"Fetching 1-minute bars into {cache}")
    for ticker in TICKERS:
        history.update_cache(cache, ticker, keys, date.today() - timedelta(days=1))
    history.update_vix(cache)


def _labels_and_signals(config: dict, cache: Path) -> tuple[dict, dict, dict]:
    calibration = _load_calibration(cache)
    vix = history.load_vix(cache)
    if not vix:
        raise SystemExit("No VIX history - run: python research.py fetch")
    exit_cfg = next(s["exit"] for s in config["shadow_strategies"] if s["name"] == "autopilot_point")
    sessions, labels, counts = {}, {}, defaultdict(int)
    for ticker in TICKERS:
        rows = history.load_bars(cache, ticker)
        if not rows:
            raise SystemExit(f"No {ticker} bars - run: python research.py fetch")
        sessions[ticker] = session_lab.sessions_from_bars(rows)
        k, half = calibration["k"][ticker], calibration["half_spread"][ticker]
        for session in sessions[ticker]:
            counts["sessions"] += 1
            if not session.complete():
                counts["incomplete or half-day"] += 1
                continue
            if session.day not in vix:
                counts["no VIX"] += 1
                continue
            label = session_lab.label_session(session, k * vix[session.day][0] / 100.0,
                                              exit_cfg, half_spread=half,
                                              fees=round_trip_fees(1, config.get("costs")))
            if label is None:
                counts["unpriceable"] += 1
                continue
            labels[(ticker, session.day)] = label
    signals = session_lab.build_signals(sessions, {d: c for d, (_, c) in vix.items()})
    counts["labelled"] = len(labels)
    return labels, signals, dict(counts)


def _fmt(value, spec="+.1f", none="-"):
    return none if value is None else format(value, spec)


def _pct(value) -> str:
    return "-" if value is None else f"{value:+.1f}%"


def _table(results: list[dict]) -> list[str]:
    periods = [p for p, _, _ in session_lab.PERIODS]
    lines = ["| Signal | Side | Days | Excess/trade | t | " + " | ".join(periods)
             + " | Net since 2022 | Win % | Verdict |",
             "|---|---|---|---|---|" + "---|" * len(periods) + "---|---|---|"]
    for r in results:
        cells = [f"{_fmt(r['periods'][p]['mean'])} ({r['periods'][p]['days']})" for p in periods]
        lines.append(f"| {r['signal']} | {r['orientation']} | {r['days']} | "
                     f"{_pct(r['mean_excess'])} | {r['t']:+.2f} | " + " | ".join(cells)
                     + f" | {_pct(r['net_since_2022'])} | {_fmt(r['win_rate'], '.0f')} | "
                     f"**{r['verdict']}** |")
    return lines


def cmd_run(config: dict, report: str | None) -> None:
    _, cache = _paths(config)
    calibration = _load_calibration(cache)
    labels, signals, counts = _labels_and_signals(config, cache)
    floor = session_lab.noise_floor(len(session_lab.SIGNALS) * len(session_lab.ORIENTATIONS))
    results = session_lab.run_all(signals, labels)
    strong = session_lab.run_all(signals, labels, min_strength=0.5)
    nulls = session_lab.null_summary(labels)

    lines = [f"Sessions: {counts}", "",
             f"Calibration: k = {json.dumps(calibration['k'])}, half-spread = "
             f"{json.dumps(calibration['half_spread'])}", "",
             "Blind trade (return on premium per trade):", "",
             "| Period | Ticker-sessions | Coin flip | Always call | Always put |",
             "|---|---|---|---|---|"]
    for period, n in nulls.items():
        lines.append(f"| {period} | {n['sessions']} | {n['coin']:+.1f}% | {n['call']:+.1f}% | "
                     f"{n['put']:+.1f}% |")
    lines += ["", f"All 20 tests (noise floor t = {floor:.2f}); per-period cells are mean "
              f"excess % (days):", ""] + _table(results)
    lines += ["", "Descriptive only - same tests restricted to |score| >= 0.5:", ""] + _table(strong)
    text = "\n".join(lines)
    print(text)
    if report:
        Path(report).write_text(text + "\n", encoding="utf-8")
        print(f"\nWrote {report}")


def _read_dates(path: Path) -> set:
    import csv
    if not path.exists():
        return set()
    with open(path, newline="", encoding="utf-8") as fh:
        return {date.fromisoformat(row["date"]) for row in csv.DictReader(fh) if row.get("date")}


def _load_events(cache: Path) -> tuple[set, set, set, list, dict]:
    """FOMC / CPI / jobs dates and mega-cap earnings from events_raw/, plus the
    span each source covers (a slice is only judged inside its span)."""
    import csv
    raw = cache / "events_raw"
    fomc, cpi, jobs = (_read_dates(raw / f"{n}.csv") for n in ("fomc", "cpi", "jobs"))
    earnings, first_by_ticker, last = [], {}, None
    path = raw / "earnings.csv"
    if path.exists():
        with open(path, newline="", encoding="utf-8") as fh:
            for row in csv.DictReader(fh):
                if not row.get("date"):
                    continue
                day = date.fromisoformat(row["date"])
                earnings.append((day, (row.get("timing") or "amc").strip().lower()))
                ticker = row.get("ticker", "?")
                first_by_ticker[ticker] = min(first_by_ticker.get(ticker, day), day)
                last = max(last or day, day)
    covered = {}
    for name, days in (("fomc", fomc), ("cpi", cpi), ("jobs", jobs)):
        if days:
            covered[name] = (min(days), max(days))
    if earnings:
        # only where all six names are covered - a missing ticker would read as "no event"
        covered["after_megacap_earnings"] = (max(first_by_ticker.values()), last)
    return fomc, cpi, jobs, earnings, covered


def _slice_table(rows: list[dict]) -> list[str]:
    lines = ["| Slice | Days | Excess in slice | Elsewhere | t (difference) | Verdict |",
             "|---|---|---|---|---|---|"]
    for r in rows:
        lines.append(f"| {r['slice']} | {r['days']} | {_pct(r['mean_in'])} | {_pct(r['mean_out'])} | "
                     f"{r['t_diff']:+.2f} | {r['verdict']} |")
    return lines


def cmd_intraday(config: dict, report: str | None) -> None:
    _, cache = _paths(config)
    calibration = _load_calibration(cache)
    vix = history.load_vix(cache)
    exit_cfg = next(s["exit"] for s in config["shadow_strategies"] if s["name"] == "autopilot_point")
    sessions = {t: session_lab.sessions_from_bars(history.load_bars(cache, t)) for t in TICKERS}

    def sigma_for(ticker, day):
        return calibration["k"][ticker] * vix[day][0] / 100.0 if day in vix else None

    signals_by_time, labels_by_time = {}, {}
    for minute in intraday_lab.DECISIONS:
        signals_by_time[minute] = intraday_lab.build_signals_at(sessions, minute)
        labels_by_time[minute] = intraday_lab.build_labels_at(
            sessions, minute, sigma_for, exit_cfg, calibration["half_spread"],
            fees=round_trip_fees(1, config.get("costs")))
    results = intraday_lab.run_main_tests(signals_by_time, labels_by_time)

    fomc, cpi, jobs, earnings, covered = _load_events(cache)
    trading_days = sorted({s.day for ss in sessions.values() for s in ss})
    tags = intraday_lab.event_tags(trading_days, fomc, cpi, jobs, earnings)

    # the 10:00 edge from the first study, for its slices
    labels_10 = {}
    for ticker, ss in sessions.items():
        for s in ss:
            sigma = sigma_for(ticker, s.day)
            if s.complete() and sigma:
                label = session_lab.label_session(s, sigma, exit_cfg,
                                                  calibration["half_spread"][ticker],
                                                  fees=round_trip_fees(1, config.get("costs")))
                if label:
                    labels_10[(ticker, s.day)] = label
    signals_10 = session_lab.build_signals(sessions, {d: c for d, (_, c) in vix.items()})

    floor = session_lab.noise_floor(intraday_lab.MAIN_TESTS)
    lines = [f"Event coverage: " + ", ".join(f"{k} {v[0]}..{v[1]}" for k, v in covered.items())
             + f"; tagged days: " + ", ".join(
                 f"{t} {sum(1 for d in tags.values() if t in d)}" for t in intraday_lab.EVENT_TAGS), "",
             f"### Main tests: 32 (noise floor t = {floor:.2f})", "",
             "| Time | " + _table(results)[0][2:]]
    lines.append("|---|" + _table(results)[1][1:])
    for r, row in zip(results, _table(results)[2:]):
        lines.append(f"| {r['time']} " + row)

    lines += ["", "### Slices", ""]
    to_slice = [("gap_behaviour", 1, "10:00", signals_10, labels_10)]
    to_slice += [(r["signal"], 1 if r["orientation"] == "follow" else -1, r["time"],
                  signals_by_time[r["minute"]], labels_by_time[r["minute"]])
                 for r in results if r["verdict"] == "PASS"]
    for name, sign, clock, sigs, labs in to_slice:
        side = "follow" if sign > 0 else "fade"
        lines += [f"**{name} ({side}) at {clock}** — slice noise floor t = "
                  f"{session_lab.noise_floor(len(intraday_lab.SLICES)):.2f}", ""]
        lines += _slice_table(intraday_lab.slice_report(sigs, labs, name, sign, tags, covered))
        lines.append("")

    lines += ["### Blind trade by slice (descriptive only — net level not trustworthy)", "",
              "| Slice | " + " | ".join(intraday_lab.DECISIONS.values()) + " |",
              "|---|" + "---|" * len(intraday_lab.DECISIONS)]
    profiles = {m: intraday_lab.blind_profile(labels_by_time[m], tags) for m in intraday_lab.DECISIONS}
    for slice_name in ("all",) + intraday_lab.SLICES:
        cells = [f"{profiles[m][slice_name]['coin']:+.1f}% ({profiles[m][slice_name]['n']})"
                 if slice_name in profiles[m] else "-" for m in intraday_lab.DECISIONS]
        lines.append(f"| {slice_name} | " + " | ".join(cells) + " |")

    text = "\n".join(lines)
    print(text)
    if report:
        Path(report).write_text(text + "\n", encoding="utf-8")
        print(f"\nWrote {report}")


# What passed before 2026-10-20 and is now forward-tested. Out-of-sample means
# only sessions after the pre-registration date - nothing here gets re-fitted.
OOS_TESTS = (("gap_behaviour", 30, "10:00"), ("orb15", 30, "10:00"),
             ("trail30", 60, "10:30"), ("orb15", 60, "10:30"))
OOS_SINCE = "2026-10-21"


def oos_summary(results: list[dict], since: str) -> str:
    """One push-sized line per signal."""
    parts = []
    for r in results:
        if r["excess"] is None:
            parts.append(f"{r['name']} {r['time']}: {r['days']}d, too early")
        else:
            parts.append(f"{r['name']} {r['time']}: {r['excess']:+.1f}%/day over {r['days']}d "
                         f"(t {r['t']:+.1f}) - {r['read']}")
    return f"Since {since}: " + "; ".join(parts)


def _push_summary(config: dict, body: str) -> None:
    """Sends the summary to every device with notifications on (same keys and
    subscriptions as the app's alerts). Quietly skipped when there are none."""
    from webapi import push
    db, _ = _paths(config)
    if not push.AVAILABLE or not push.subscriptions(db):
        print("push: no devices subscribed - skipped")
        return
    result = push.send(db, push.load_or_create_key(db), None, {
        "title": "Monthly re-test: morning signals", "body": body,
        "tag": "oos", "url": "/#lab"})
    print(f"push: {result}")


def cmd_oos(config: dict, since: str, fetch: bool, push_result: bool = False) -> None:
    """The pre-registered signals (follow) on sessions from `since` on: the
    same label and excess as the research, no re-fitting. History before
    `since` is used only for the 20-session medians."""
    db, cache = _paths(config)
    if fetch:
        keys = history.load_keys(Path(db).parent)
        for ticker in TICKERS:
            # from last year on: in January the old year's file still has to be completed
            history.update_cache(cache, ticker, keys, date.today() - timedelta(days=1),
                                 first_year=date.today().year - 1)
        history.update_vix(cache)
    calibration = _load_calibration(cache)
    vix = history.load_vix(cache)
    exit_cfg = next(s["exit"] for s in config["shadow_strategies"] if s["name"] == "autopilot_point")
    sessions = {t: session_lab.sessions_from_bars(history.load_bars(cache, t)) for t in TICKERS}
    start = date.fromisoformat(since)
    # only recent sessions need labels; signals need the full history for their medians
    recent = {t: [s for s in ss if s.day >= start] for t, ss in sessions.items()}

    def sigma_for(ticker, day):
        return calibration["k"][ticker] * vix[day][0] / 100.0 if day in vix else None

    signals = {30: session_lab.build_signals(sessions, {d: c for d, (_, c) in vix.items()}),
               60: intraday_lab.build_signals_at(sessions, 60)}
    labels = {m: intraday_lab.build_labels_at(recent, m, sigma_for, exit_cfg,
                                              calibration["half_spread"],
                                              fees=round_trip_fees(1, config.get("costs")))
              for m in (30, 60)}
    last = max((s.day for ss in recent.values() for s in ss), default=None)
    print(f"Out-of-sample since {since} (data through {last}); follow side; excess = return "
          f"minus the coin flip, % of premium, one observation per day.\n")
    print("| Signal | Time | Days | Excess/day | t | Net/day | Read |")
    print("|---|---|---|---|---|---|---|")
    results = []
    for name, minute, clock in OOS_TESTS:
        days = session_lab.daily_outcomes(signals[minute], labels[minute], name, 1)
        excess = [v["excess"] for v in days.values()]
        net = [v["net"] for v in days.values()]
        if len(excess) < 3:
            print(f"| {name} | {clock} | {len(excess)} | - | - | - | too early |")
            results.append({"name": name, "time": clock, "days": len(excess), "excess": None})
            continue
        t = session_lab._t(excess)
        read = ("too early (< 20 days)" if len(excess) < 20 else
                "holding up" if statistics.fmean(excess) > 0 else "not holding up")
        print(f"| {name} | {clock} | {len(excess)} | {_pct(statistics.fmean(excess))} | {t:+.2f} | "
              f"{_pct(statistics.fmean(net))} | {read} |")
        results.append({"name": name, "time": clock, "days": len(excess),
                        "excess": statistics.fmean(excess), "t": t, "read": read})
    summary = oos_summary(results, since)
    print("\n" + summary)
    if push_result:
        _push_summary(config, summary)


def lab_breakdown(rows: list, since: date, tz) -> dict:
    """Per strategy: trade count and mean net return, the mean P&L breakdown
    (share move, time, implied vol, spread/other, fees - % of premium), and the
    calls / puts / Fed-day splits. Only trades that logged entry and exit
    context (from 2026-10-20) get a breakdown."""
    out: dict = {}
    for row in rows:
        day = datetime.fromisoformat(row["entry_time"]).astimezone(tz).date()
        if day < since or row["pnl_pct"] is None:
            continue
        info = json.loads(row["entry_reason_json"] or "{}")
        detail = json.loads(row["exit_detail_json"]) if row["exit_detail_json"] else {}
        s = out.setdefault(row["strategy"], {"n": 0, "net": [], "parts": [], "call": [], "put": [],
                                             "fomc": [], "other_days": []})
        s["n"] += 1
        s["net"].append(row["pnl_pct"])
        s[row["option_type"]].append(row["pnl_pct"])
        s["fomc" if info.get("fomc") else "other_days"].append(row["pnl_pct"])
        if info.get("spot") and info.get("iv") and detail.get("spot") and "minutes_since_open" in detail:
            parts = option_sim.pnl_breakdown(
                row["strike"], row["option_type"], row["entry_price"], row["exit_price"],
                info["spot"], detail["spot"], info["iv"], detail.get("iv"),
                info.get("minutes_since_open", 30.0), detail["minutes_since_open"],
                row["fees"] or 0.0)
            s["parts"].append({k: v / row["entry_price"] * 100.0 for k, v in parts.items()})
    return out


def itm_vs_atm(rows: list, since: date, tz) -> dict | None:
    """The pre-registered paired test: for every (ticker, day, morning
    strategy) where both the ATM strategy and its _itm twin traded, ITM net
    return minus ATM net return (% of premium). Days pooled across the four
    pairs, one observation per day. None until anything is paired."""
    by_key: dict = {}
    for row in rows:
        day = datetime.fromisoformat(row["entry_time"]).astimezone(tz).date()
        if day < since or row["pnl_pct"] is None:
            continue
        base = row["strategy"][:-4] if row["strategy"].endswith("_itm") else row["strategy"]
        side = "itm" if row["strategy"].endswith("_itm") else "atm"
        by_key.setdefault((row["ticker"], day, base), {})[side] = row["pnl_pct"]
    per_day: dict = {}
    for (_, day, _), pair in by_key.items():
        if "itm" in pair and "atm" in pair:
            per_day.setdefault(day, []).append(pair["itm"] - pair["atm"])
    if not per_day:
        return None
    daily = [statistics.fmean(v) for v in per_day.values()]
    t = session_lab._t(daily)
    return {"days": len(daily), "pairs": sum(len(v) for v in per_day.values()),
            "mean": statistics.fmean(daily), "t": t}


def premarket_split(rows: list, since: date, tz) -> dict:
    """{class: [pnl_pct, ...]} over closed lab trades that logged their
    premarket ratio at entry (from 2026-10-30)."""
    out: dict = {}
    for row in rows:
        day = datetime.fromisoformat(row["entry_time"]).astimezone(tz).date()
        ratio = json.loads(row["entry_reason_json"] or "{}").get("premarket_ratio")
        if day < since or row["pnl_pct"] is None or ratio is None:
            continue
        out.setdefault(premarket_lab.range_class(ratio), []).append(row["pnl_pct"])
    return {cls: out[cls] for cls in ("quiet", "normal", "wide") if cls in out}


def fed_ramp(rows: list, tz) -> list[dict]:
    """The Fed-day straddle per ticker and day: call + put P&L ($, net of fees)
    and as % of the combined premium paid. Only days where both legs closed."""
    legs: dict = {}
    for row in rows:
        if row["strategy"] not in ("fomc_ramp_call", "fomc_ramp_put") or row["pnl"] is None:
            continue
        day = datetime.fromisoformat(row["entry_time"]).astimezone(tz).date()
        legs.setdefault((row["ticker"], day), []).append(row)
    out = []
    for (ticker, day), pair in sorted(legs.items(), key=lambda kv: (kv[0][1], kv[0][0])):
        if len(pair) != 2:
            continue
        paid = sum(r["entry_price"] * r["contracts"] * 100 for r in pair)
        pnl = sum(r["pnl"] for r in pair)
        out.append({"ticker": ticker, "day": day, "pnl": pnl, "pct": pnl / paid * 100 if paid else None})
    return out


def cmd_labstats(config: dict, since: str | None) -> None:
    db, _ = _paths(config)
    con = _connect_ro(db)
    tz = ZoneInfo(config["market_hours"].get("timezone", "America/New_York"))
    start = date.fromisoformat(since or str(config.get("lab_fills_honest_from", "2026-10-20")))
    columns = {r[1] for r in con.execute("PRAGMA table_info(shadow_positions)")}
    if "exit_detail_json" not in columns:
        raise SystemExit("The database hasn't been migrated yet - restart the worker first.")
    rows = con.execute("SELECT * FROM shadow_positions WHERE status = 'closed'").fetchall()
    stats = lab_breakdown(rows, start, tz)
    mean = lambda xs: statistics.fmean(xs) if xs else None  # noqa: E731
    print(f"Lab trades closed since {start}; % of premium per trade, net of fees.\n")
    print("| Strategy | Trades | Net | Share move | Time | Implied vol | Spread/other | Fees | (broken down) |")
    print("|---|---|---|---|---|---|---|---|---|")
    for name in sorted(stats, key=lambda n: -stats[n]["n"]):
        s = stats[name]
        parts = {k: mean([p[k] for p in s["parts"]]) for k in
                 ("share_move", "time", "implied_vol", "spread_and_other", "fees")}
        print(f"| {name} | {s['n']} | {_pct(mean(s['net']))} | " +
              " | ".join(_pct(parts[k]) for k in ("share_move", "time", "implied_vol",
                                                    "spread_and_other", "fees")) +
              f" | {len(s['parts'])} |")
    print("\n| Strategy | Calls | Puts | Fed days | Other days |")
    print("|---|---|---|---|---|")
    for name in sorted(stats, key=lambda n: -stats[n]["n"]):
        s = stats[name]
        cell = lambda xs: f"{_pct(mean(xs))} ({len(xs)})" if xs else "-"  # noqa: E731
        print(f"| {name} | {cell(s['call'])} | {cell(s['put'])} | {cell(s['fomc'])} | "
              f"{cell(s['other_days'])} |")
    ramp = fed_ramp(rows, tz)
    print("\nFed-day ramp (pre-registered 2026-10-21; 10:00 straddle sold at 13:55, net of fees): " +
          ("; ".join(f"{r['day']} {r['ticker']} {_pct(r['pct'])} (${r['pnl']:+.0f})" for r in ramp)
           if ramp else "no Fed days traded yet"))
    paired = itm_vs_atm(rows, start, tz)
    print("\nITM vs ATM (pre-registered 2026-10-21; ITM minus ATM, % of premium, one obs per day): " +
          (f"{_pct(paired['mean'])} per day over {paired['days']} days ({paired['pairs']} pairs), "
           f"t {paired['t']:+.2f}" if paired else "no paired trades yet"))
    split = premarket_split(rows, start, tz)
    print("\nPremarket class at entry (quiet-premarket filter, pre-registered 2026-10-29; all lab "
          "buys, % of premium per trade): " +
          (", ".join(f"{cls} {_pct(statistics.fmean(v))} ({len(v)})" for cls, v in split.items())
           if split else "no entries have logged it yet"))
    print("\nDescriptive only: the other splits are not tests (see the 2026-10-20 deep-dive report).")


def cmd_shares(config: dict, report: str | None) -> None:
    """The four forward-tested morning signals scored on the SHARE, exiting
    where the ATM option would have (analytics/share_lab.py, pre-registered
    2026-10-21), plus a descriptive hold-to-15:30 version."""
    _, cache = _paths(config)
    calibration = _load_calibration(cache)
    vix = history.load_vix(cache)
    sessions = {t: session_lab.sessions_from_bars(history.load_bars(cache, t)) for t in TICKERS}
    signals = {30: session_lab.build_signals(sessions, {d: c for d, (_, c) in vix.items()}),
               60: intraday_lab.build_signals_at(sessions, 60)}
    labels = {(m, b): {} for m in (30, 60) for b in (True, False)}
    for ticker, ss in sessions.items():
        k = calibration["k"][ticker]
        for s in ss:
            if not s.complete() or s.day not in vix:
                continue
            sigma = k * vix[s.day][0] / 100.0
            for m in (30, 60):
                for barriers in (True, False):
                    label = share_lab.label_session(s, sigma, m, barriers)
                    if label is not None:
                        labels[(m, barriers)][(ticker, s.day)] = label
    floor = session_lab.noise_floor(len(share_lab.TESTS))
    results, descriptive = [], []
    for name, minute, clock in share_lab.TESTS:
        r = session_lab.evaluate_test(signals[minute], labels[(minute, True)], name, 1, floor)
        r["time"] = clock
        results.append(r)
        d = session_lab.evaluate_test(signals[minute], labels[(minute, False)], name, 1, floor)
        d["time"] = clock
        descriptive.append(d)

    def table(rows: list[dict]) -> list[str]:
        periods = [p for p, _, _ in session_lab.PERIODS]
        out = ["| Signal | Time | Days | Excess bps/trade | t | " + " | ".join(periods) +
               " | Net since 2022 (bps) | Verdict |",
               "|---|---|---|---|---|" + "---|" * len(periods) + "---|---|"]
        for r in rows:
            cells = [f"{_fmt(r['periods'][p]['mean'], '+.2f')} ({r['periods'][p]['days']})"
                     for p in periods]
            out.append(f"| {r['signal']} | {r['time']} | {r['days']} | {_fmt(r['mean_excess'], '+.2f')} | "
                       f"{r['t']:+.2f} | " + " | ".join(cells) +
                       f" | {_fmt(r['net_since_2022'], '+.2f')} | **{r['verdict']}** |")
        return out

    lines = [f"Morning signals on the share (follow side; 1 bp round-trip cost; noise floor "
             f"t = {floor:.2f})", "",
             "Pre-registered: exit where the ATM option would hit +50% / -35% (static levels "
             "at entry), else 15:30.", ""] + table(results) + [
             "", "Descriptive only: plain hold to 15:30.", ""] + table(descriptive)
    text = "\n".join(lines)
    print(text)
    if report:
        Path(report).write_text(text + "\n", encoding="utf-8")
        print(f"\nWrote {report}")


def cmd_premarket(config: dict, report: str | None) -> None:
    """The pre-registered premarket tests (analytics/premarket_lab.py,
    2026-10-29): two direction signals on the 10:00 option label, and whether
    a wide premarket means a day that moves more than the option price expects."""
    _, cache = _paths(config)
    pre_dir = history.premarket_dir(cache)
    labels, signals, _ = _labels_and_signals(config, cache)
    calibration = _load_calibration(cache)
    vix = history.load_vix(cache)
    pre_signals, ratios, outcomes = {}, {}, {}
    for ticker in TICKERS:
        pre_rows = history.load_bars(pre_dir, ticker)
        if not pre_rows:
            raise SystemExit(f"No {ticker} premarket bars - run: python research.py fetch --premarket")
        sessions = session_lab.sessions_from_bars(history.load_bars(cache, ticker))
        pre = premarket_lab.premarket_from_bars(pre_rows)
        for day, scores in premarket_lab.ticker_signals(sessions, pre).items():
            key = (ticker, day)
            pre_signals[key] = {**signals.get(key, {}), **scores}
            if "range_ratio" in scores:
                ratios[key] = scores["range_ratio"]
        k = calibration["k"][ticker]
        for session in sessions:
            if session.complete() and session.day in vix:
                outcome = premarket_lab.move_vs_implied(session, k * vix[session.day][0] / 100.0)
                if outcome is not None:
                    outcomes[(ticker, session.day)] = outcome
    floor = session_lab.noise_floor(premarket_lab.TESTS)
    results = [session_lab.evaluate_test(pre_signals, labels, name, 1, floor)
               for name in ("pre_drift", "pre_levels")]
    rng = premarket_lab.evaluate_range(ratios, outcomes, floor)
    straddle = premarket_lab.straddle_by_class(ratios, labels)
    agree = {other: premarket_lab.agreement(pre_signals, "pre_drift", other)
             for other in ("gap_direction", "gap_behaviour")}

    periods = [p for p, _, _ in session_lab.PERIODS]
    lines = [f"Premarket tests (pre-registered 2026-10-29; noise floor t = {floor:.2f})", "",
             "Direction at 10:00 (option label, follow side, net of costs):", ""] + _table(results) + [
             "", f"Volatility: |move 10:00-15:30| / implied move, WIDE premarket (ratio >= "
             f"{premarket_lab.WIDE}) vs QUIET (<= 1/{premarket_lab.WIDE}), one value per day:", "",
             "| Test | Days wide / quiet | Wide | Quiet | t | " + " | ".join(periods) +
             " | Wide since 2022 | Verdict |",
             "|---|---|---|---|---|" + "---|" * len(periods) + "---|---|",
             f"| pre_range | {rng['days'][0]} / {rng['days'][1]} | {_fmt(rng['wide_mean'], '.2f')} | "
             f"{_fmt(rng['quiet_mean'], '.2f')} | {rng['t']:+.2f} | " +
             " | ".join(f"{_fmt(rng['periods'][p]['wide'], '.2f')} / {_fmt(rng['periods'][p]['quiet'], '.2f')}"
                        for p in periods) +
             f" | {_fmt(rng['wide_since_2022'], '.2f')} | **{rng['verdict']}** |", "",
             "Descriptive only:", "",
             "- 10:00 straddle (simulated, call + put, net of costs, % of premium per leg): " +
             ", ".join(f"{cls} {_pct(v['mean'])} ({v['days']} days)" for cls, v in straddle.items()),
             "- pre_drift agrees with " + ", ".join(
                 f"{other} on {_fmt(v['agree_pct'], '.0f')}% of {v['days']} days"
                 for other, v in agree.items())]
    text = "\n".join(lines)
    print(text)
    if report:
        Path(report).write_text(text + "\n", encoding="utf-8")
        print(f"\nWrote {report}")


# --- real-price replay (docs/superpowers/specs/2026-12-06-real-price-replay-design.md) ---

OPTIONS_FROM = date(2024, 2, 1)         # Alpaca's option history starts in February 2024
SPREADS_FILE = "spreads.json"
SPREAD_BUCKETS = {"1000": (30, 35), "1030": (60, 65), "exit": (355, 362)}   # minutes since open
SPREADS_SINCE = "2026-10-20"
LAB_MINUTES = {"morning_gap": 30, "morning_orb": 30, "null_call": 30, "null_put": 30,
               "null_coin": 30, "morning_trail_1030": 60, "morning_orb_1030": 60,
               "morning_confirmed_1030": 60}


def _replay_sessions(cache: Path) -> tuple[dict, dict]:
    """({ticker: {day: (session, spot at 10:00, spot at 10:30)}} for complete
    sessions in the replay window, {ticker: full adjusted session list}).
    Spots and the window's sessions come from the RAW (as-traded) bars: a
    strike must be picked from the price that traded, and the adjusted series
    sits up to ~$15 below it in 2024 (dividends). Signals keep using the
    adjusted series, exactly as the research did."""
    out, full = {}, {}
    for ticker in TICKERS:
        rows = history.load_bars(cache, ticker)
        raw = history.load_bars(history.raw_dir(cache), ticker)
        if not rows or not raw:
            raise SystemExit(f"No {ticker} bars - run: python research.py fetch --options")
        full[ticker] = session_lab.sessions_from_bars(rows)
        out[ticker] = {}
        for s in session_lab.sessions_from_bars(raw):
            if not (OPTIONS_FROM <= s.day <= option_replay.END) or not s.complete():
                continue
            path = s.path()
            s1000, s1030 = option_sim.spot_at(path, 30), option_sim.spot_at(path, 60)
            if s1000 and s1030:
                out[ticker][s.day] = (s, s1000, s1030)
    return out, full


def cmd_fetch_options(config: dict) -> None:
    db, cache = _paths(config)
    keys = history.load_keys(Path(db).parent)
    print(f"Updating raw (unadjusted) share bars into {history.raw_dir(cache)}")
    for ticker in TICKERS:
        history.update_cache(history.raw_dir(cache), ticker, keys, date.today() - timedelta(days=1),
                             first_year=OPTIONS_FROM.year, adjustment="raw")
    days, _ = _replay_sessions(cache)
    target = option_history.options_dir(cache)
    print(f"Fetching 0DTE option minute bars into {target}")
    for ticker in TICKERS:
        needs = {d: option_replay.contracts_needed(s1000, s1030)
                 for d, (_, s1000, s1030) in days[ticker].items()}
        n = option_history.update_cache(cache, ticker, needs, keys)
        print(f"  {ticker}: {n} new days ({len(needs)} sessions in the window)")


def cmd_calibrate_options(config: dict) -> None:
    """Half the median ATM bid-ask spread per ticker and time bucket, from the
    app's own quote log since the honest-fill cutover. Written beside the cache."""
    db, cache = _paths(config)
    con = _connect_ro(db)
    result = {"since": SPREADS_SINCE, "created": date.today().isoformat(), "h": {}, "samples": {}}
    for ticker in TICKERS:
        result["h"][ticker], result["samples"][ticker] = {}, {}
        for bucket, (lo, hi) in SPREAD_BUCKETS.items():
            spreads = [r["ask"] - r["bid"] for r in con.execute(
                "SELECT bid, ask FROM quote_snapshots WHERE ticker=? AND bid > 0 AND ask >= bid "
                "AND minutes_since_open BETWEEN ? AND ? AND timestamp >= ?",
                (ticker, lo, hi, SPREADS_SINCE))]
            if not spreads:
                raise SystemExit(f"No {ticker} quotes in the {bucket} bucket")
            result["h"][ticker][bucket] = round(statistics.median(spreads), 4) / 2
            result["samples"][ticker][bucket] = len(spreads)
            print(f"  {ticker} {bucket}: median spread ${statistics.median(spreads):.3f} "
                  f"over {len(spreads)} quotes -> h = ${result['h'][ticker][bucket]:.4f}")
    target = option_history.options_dir(cache) / SPREADS_FILE
    target.parent.mkdir(parents=True, exist_ok=True)
    target.write_text(json.dumps(result, indent=2), encoding="utf-8")
    print(f"Saved {target}")


def _replay_signals(full: dict, cache: Path) -> dict:
    """{(ticker, day): {signal: score}} with the five pre-declared signals."""
    vix = history.load_vix(cache)
    at_1000 = session_lab.build_signals(full, {d: c for d, (_, c) in vix.items()})
    at_1030 = intraday_lab.build_signals_at(full, 60)
    out = {}
    for key in set(at_1000) | set(at_1030):
        a, b = at_1000.get(key, {}), at_1030.get(key, {})
        trail, orb = b.get("trail30"), b.get("orb15")
        out[key] = {"gap_behaviour": a.get("gap_behaviour"), "orb15": a.get("orb15"),
                    "trail30": trail, "orb15_1030": orb,
                    "confirmed": morning.confirmed_score(trail, orb)}
    return out


def _mean(values) -> float | None:
    values = list(values)
    return statistics.fmean(values) if values else None


def _years(summary: dict) -> str:
    return " | ".join(f"{_fmt(y['mean'])} ({y['days']})" for y in summary["years"].values())


def _lab_crosscheck(config: dict, trades_by_key: dict) -> list[str]:
    """The lab's honest-fill trades vs the replay's same ticker, day, minute and side."""
    db, _ = _paths(config)
    con = _connect_ro(db)
    pairs = defaultdict(list)
    names = ",".join(f"'{n}'" for n in LAB_MINUTES)
    for row in con.execute(f"SELECT strategy, ticker, option_type, entry_time, pnl_pct FROM "
                           f"shadow_positions WHERE status='closed' AND pnl_pct IS NOT NULL "
                           f"AND strategy IN ({names}) AND entry_time >= ?",
                           (config.get("lab_fills_honest_from", "2026-10-20"),)):
        day, _ = _moment(row["entry_time"])
        trade = trades_by_key.get((row["ticker"], day), {}).get(
            ("atm", LAB_MINUTES[row["strategy"]], row["option_type"], "E0"))
        if trade is not None:
            pairs[row["strategy"]].append((row["pnl_pct"], trade.ret_pct))
    lines = ["| Lab strategy | Trades matched | Lab mean | Replay mean | Correlation |",
             "|---|---|---|---|---|"]
    for name, rows in sorted(pairs.items()):
        lab, rep = [a for a, _ in rows], [b for _, b in rows]
        corr = statistics.correlation(lab, rep) if len(rows) > 2 else None
        lines.append(f"| {name} | {len(rows)} | {_pct(_mean(lab))} | {_pct(_mean(rep))} | "
                     f"{_fmt(corr, '+.2f')} |")
    return lines


def _simulator_check(config: dict, cache: Path, kept: dict, days: dict, signals: dict,
                     trades_by_key: dict) -> list[str]:
    """The Black-Scholes label at 10:30 (E0) vs the real replay, same ticker-days."""
    calibration = _load_calibration(cache)
    vix = history.load_vix(cache)
    fees = round_trip_fees(1, config.get("costs"))
    rows = defaultdict(list)
    for ticker, good in kept.items():
        k, half = calibration["k"][ticker], calibration["half_spread"][ticker]
        for day in good:
            if day not in vix:
                continue
            session = days[ticker][day][0]
            label = session_lab.label_session(session, k * vix[day][0] / 100.0, option_replay.E0,
                                              half_spread=half, decision_minute=60, fees=fees)
            real = trades_by_key[(ticker, day)]
            if label is None:
                continue
            trail = (signals.get((ticker, day)) or {}).get("trail30")
            for side in ("call", "put"):
                trade = real.get(("atm", 60, side, "E0"))
                if trade is not None:
                    rows[side].append((label[side], trade.ret_pct,
                                       _exit_class(label[f"{side}_exit"]) == _exit_class(trade.exit_reason)))
                    if trail and (side == "call") == (trail > 0):
                        rows["trail30 side"].append(rows[side][-1])
    lines = ["| Trade (10:30, E0) | Ticker-days | Simulated mean | Real mean | Correlation | "
             "Exit class agrees |", "|---|---|---|---|---|---|"]
    for name, r in rows.items():
        sim, real = [a for a, _, _ in r], [b for _, b, _ in r]
        lines.append(f"| {name} | {len(r)} | {_pct(_mean(sim))} | {_pct(_mean(real))} | "
                     f"{statistics.correlation(sim, real):+.2f} | "
                     f"{sum(1 for *_, ok in r if ok) / len(r):.0%} |")
    return lines


def cmd_realprice(config: dict, report: str | None) -> None:
    _, cache = _paths(config)
    spreads_path = option_history.options_dir(cache) / SPREADS_FILE
    if not spreads_path.exists():
        raise SystemExit("No spread calibration - run: python research.py calibrate-options")
    h = json.loads(spreads_path.read_text(encoding="utf-8"))["h"]
    fees = round_trip_fees(1, config.get("costs"))
    days, full = _replay_sessions(cache)

    # --- the coverage check: a hard stop before any result --------------------------------
    legbars = {t: option_history.load_legbars(cache, t) for t in TICKERS}
    with_bars = {t: {d for d, legs in legbars[t].items() if any(legs.values())} for t in TICKERS}
    both = with_bars["SPY"] & with_bars["QQQ"]
    if not both:
        raise SystemExit("No day has option bars for both tickers - run: python research.py fetch --options")
    start = min(both)
    complete = {t: {d for d in days[t] if d >= start} for t in TICKERS}
    good = {t: {d for d in complete[t]
                if option_replay.usable(legbars[t].get(d, {}), days[t][d][1], days[t][d][2])}
            for t in TICKERS}
    cov = option_replay.coverage(good, complete)
    lines = [f"Window: {start} .. {option_replay.END}. Half-spreads h ($): {json.dumps(h)}. "
             f"Fees ${fees:.2f} a leg, round trip.", "",
             "Coverage (unusable / complete sessions):", "",
             "| Ticker | Year | Unusable | Sessions | Kept |", "|---|---|---|---|---|"]
    for (ticker, year), (lost, total) in sorted(cov["lost"].items()):
        lines.append(f"| {ticker} | {year} | {lost} | {total} | "
                     f"{'no' if (ticker, year) in cov['dropped'] else 'yes'} |")
    lines += ["", f"Days with at least one usable ticker: {cov['days']} "
              f"(the plan needs {option_replay.MIN_DAYS})."]
    if not cov["enough"]:
        print("\n".join(lines + ["", "COVERAGE CHECK FAILED - no results computed (plan, section 1)."]))
        return

    # --- replay every kept ticker-day at h, 3h and 0 --------------------------------------
    signals = _replay_signals(full, cache)
    trades = {m: {} for m in option_replay.STRESS}
    for ticker, kept_days in cov["kept"].items():
        for day in sorted(kept_days):
            _, s1000, s1030 = days[ticker][day]
            scores = signals.get((ticker, day), {})
            for mult in option_replay.STRESS:
                trades[mult][(ticker, day)] = option_replay.replay_day(
                    legbars[ticker][day], s1000, s1030, scores, h[ticker], fees, mult)

    def rows_for(mult, fn):
        out = defaultdict(dict)
        for key, day_trades in trades[mult].items():
            for test, value in fn(day_trades, signals.get(key, {})).items():
                out[test][key] = value
        return out

    floor = option_replay.FLOOR
    years = " | ".join(str(y) for y in option_replay.YEARS)

    # --- A. direction ----------------------------------------------------------------------
    direction = {m: rows_for(m, option_replay.direction_rows) for m in option_replay.STRESS}
    lines += ["", f"## A. Direction on real prices (5 tests, noise floor t = {floor:.2f})", "",
              f"| Test | Days | Excess/trade | t | {years} | Net/trade | Net at 3h | Net at h=0 | "
              f"Win % | Verdict |", "|---|---|---|---|" + "---|" * len(option_replay.YEARS)
              + "---|---|---|---|---|"]
    for test, _, _ in option_replay.DIRECTION_TESTS:
        base = direction[1].get(test, {})
        if not base:
            lines.append(f"| {test} | 0 | - | - | | | | | | no trades |")
            continue
        v = option_replay.direction_verdict(
            option_replay.per_day({k: e for k, (_, e) in base.items()}),
            option_replay.per_day({k: n for k, (n, _) in base.items()}))
        stress = {m: option_replay.summarize(option_replay.per_day(
            {k: n for k, (n, _) in direction[m].get(test, {}).items()}))["mean"] for m in (3, 0)}
        robust = " (robust)" if v["verdict"] == "PASS" and (stress[3] or 0) > 0 else ""
        wins = sum(1 for n, _ in base.values() if n > 0) / len(base) * 100
        lines.append(f"| {test} | {v['excess']['days']} | {_pct(v['excess']['mean'])} | "
                     f"{v['excess']['t']:+.2f} | {_years(v['excess'])} | {_pct(v['net']['mean'])} | "
                     f"{_pct(stress[3])} | {_pct(stress[0])} | {wins:.0f} | **{v['verdict']}**{robust} |")

    # --- B. exits --------------------------------------------------------------------------
    exits = rows_for(1, option_replay.exit_rows)
    lines += ["", f"## B. Exits on trail30@10:30, each vs today's exits (3 tests, floor t = {floor:.2f})",
              "", f"| Exit set | Days | Net difference/trade | t | {years} | Verdict |",
              "|---|---|---|---|" + "---|" * len(option_replay.YEARS) + "---|"]
    for name in ("E1", "E2", "E3"):
        v = option_replay.exit_verdict(option_replay.per_day(exits.get(name, {})))
        lines.append(f"| {name} {option_replay.EXIT_NAMES[name]} | {v['diff']['days']} | "
                     f"{_pct(v['diff']['mean'])} | {v['diff']['t']:+.2f} | {_years(v['diff'])} | "
                     f"**{v['verdict']}** |")
    lines += ["", "Descriptive: the coin-flip trade at 10:30 under each exit set (net per trade):", "",
              "| Exit set | Days | Net/trade | t |", "|---|---|---|---|"]
    for name in option_replay.EXIT_SETS:
        s = option_replay.summarize(option_replay.per_day(exits.get(f"coin {name}", {})))
        lines.append(f"| {name} {option_replay.EXIT_NAMES.get(name, 'today')} | {s['days']} | "
                     f"{_pct(s['mean'])} | {s['t']:+.2f} |")

    # --- C. selling --------------------------------------------------------------------------
    lines += ["", f"## C. Selling premium at 10:30 (4 tests, floor t = {floor:.2f}); return on maximum risk",
              "", f"| Test | Days | Net/trade | t | {years} | Net at 3h | Net at h=0 | Win % | "
              f"Worst day | Worst 5% | $ / day (1 lot each) | Deepest drawdown $ | Verdict |",
              "|---|---|---|---|" + "---|" * len(option_replay.YEARS) + "---|---|---|---|---|---|---|---|"]
    sell_keys = [("sell", t) for t in option_replay.SELL_TESTS] + [("sell_coin",)]
    for key in sell_keys:
        def collect(mult):
            out = {k: d[key] for k, d in trades[mult].items() if d.get(key) is not None}
            return out
        base = collect(1)
        if not base:
            continue
        dollars = defaultdict(float)
        for (_, day), t in base.items():
            dollars[day] += t.pnl
        v = option_replay.selling_verdict(option_replay.per_day({k: t.ret_pct for k, t in base.items()}),
                                          dict(dollars))
        stress = {m: option_replay.summarize(option_replay.per_day(
            {k: t.ret_pct for k, t in collect(m).items()}))["mean"] for m in (3, 0)}
        coin = key == ("sell_coin",)
        verdict = "descriptive" if coin else v["verdict"]
        robust = " (robust)" if verdict == "PASS" and (stress[3] or 0) > 0 else ""
        wins = sum(1 for t in base.values() if t.ret_pct > 0) / len(base) * 100
        name = "C4 coin flip (both sides averaged)" if coin else key[1]
        lines.append(f"| {name} | {v['net']['days']} | {_pct(v['net']['mean'])} | {v['net']['t']:+.2f} | "
                     f"{_years(v['net'])} | {_pct(stress[3])} | {_pct(stress[0])} | {wins:.0f} | "
                     f"{_pct(v['worst_day'])} | {_pct(v['worst_5pct'])} | "
                     f"{_fmt(v['dollars_per_day'], '+.2f')} | {v['max_drawdown']:,.0f} | "
                     f"**{verdict}**{robust} |")

    # --- descriptive -------------------------------------------------------------------------
    lines += ["", "## Descriptive", "", "Controls (today's exits, net per trade):", "",
              "| Trade | Days | Net/trade | t |", "|---|---|---|---|"]
    for minute, clock in ((30, "10:00"), (60, "10:30")):
        for label, sides in (("always call", ("call",)), ("always put", ("put",)),
                             ("coin flip", ("call", "put"))):
            rows = {}
            for key, d in trades[1].items():
                ts = [d.get(("atm", minute, s, "E0")) for s in sides]
                if all(t is not None for t in ts):
                    rows[key] = _mean(t.ret_pct for t in ts)
            s = option_replay.summarize(option_replay.per_day(rows))
            lines.append(f"| {label} {clock} | {s['days']} | {_pct(s['mean'])} | {s['t']:+.2f} |")

    lines += ["", "Costs per trade (spread = net at h=0 minus net at h; fees as % of premium or risk):", "",
              "| Trade | Spread cost | Fees |", "|---|---|---|"]
    cost_keys = [("ATM single 10:00", ("atm", 30, "call", "E0")), ("ATM single 10:30", ("atm", 60, "call", "E0"))]
    cost_keys += [(t, ("sell", t)) for t in option_replay.SELL_TESTS[:3]]
    for label, key in cost_keys:
        pairs = [(trades[0][k][key], trades[1][k][key]) for k in trades[1]
                 if trades[1][k].get(key) is not None and trades[0][k].get(key) is not None]
        if pairs:
            lines.append(f"| {label} | {_mean(a.ret_pct - b.ret_pct for a, b in pairs):.1f}% | "
                         f"{_mean(b.fees / (b.basis * 100) * 100 for _, b in pairs):.1f}% |")

    lines += ["", "Per ticker (net per trade, today's exits; days):", "", "| Test | SPY | QQQ |", "|---|---|---|"]
    for test, _, _ in option_replay.DIRECTION_TESTS:
        cells = []
        for ticker in TICKERS:
            vals = [n for (t, _), (n, _) in direction[1].get(test, {}).items() if t == ticker]
            cells.append(f"{_pct(_mean(vals))} ({len(vals)})")
        lines.append(f"| {test} | " + " | ".join(cells) + " |")
    for key in sell_keys[:4]:
        cells = []
        for ticker in TICKERS:
            vals = [d[key].ret_pct for (t, _), d in trades[1].items() if t == ticker and d.get(key)]
            cells.append(f"{_pct(_mean(vals))} ({len(vals)})")
        lines.append(f"| {key[1]} | " + " | ".join(cells) + " |")

    lines += ["", "Simulator check (the Black-Scholes label vs real prices, same ticker-days):", ""]
    lines += _simulator_check(config, cache, cov["kept"], days, signals, trades[1])
    lines += ["", "Lab cross-check (the lab's honest-fill trades vs the replay, same ticker, day, side):", ""]
    lines += _lab_crosscheck(config, trades[1])
    lines += ["", f"Days after {option_replay.END}: none in this run (the window ends there; later "
              f"days will be reported separately as 'since the plan')."]

    text = "\n".join(lines)
    print(text)
    if report:
        Path(report).write_text(text + "\n", encoding="utf-8")
        print(f"\nWrote {report}")

FILL_GAP_SINCE = "2026-10-20"   # first session priced by the delay correction (PR #27)


def _fill_gap_inputs(con: sqlite3.Connection, since: date, until: date):
    rows = []
    for r in con.execute("SELECT ticker, timestamp, strike, spot, bid, ask FROM quote_snapshots "
                         "WHERE option_type = 'call' AND timestamp >= ? ORDER BY timestamp",
                         (since.isoformat(),)):
        day, minute = fill_gap.minute_of(r["timestamp"])
        if (r["ticker"] in TICKERS and day <= until and 0 <= minute < fill_gap.CLOSE
                and r["spot"] and r["bid"] and r["ask"] and r["ask"] >= r["bid"]):
            rows.append(fill_gap.QuoteRow(r["ticker"], day, minute, r["strike"], r["spot"],
                                          (r["bid"] + r["ask"]) / 2))
    fills = []
    for r in con.execute("SELECT strategy, ticker, option_type, strike, expiration, entry_price, "
                         "entry_time, exit_price, exit_time, exit_reason FROM shadow_positions "
                         "WHERE status = 'closed' AND exit_time IS NOT NULL AND entry_time >= ?",
                         (since.isoformat(),)):
        day, entry_minute = fill_gap.minute_of(r["entry_time"])
        exit_day, exit_minute = fill_gap.minute_of(r["exit_time"])
        if (r["ticker"] in TICKERS and r["expiration"] == day.isoformat() and exit_day == day
                and day <= until and r["exit_price"] is not None):
            fills.append(fill_gap.Fill(r["strategy"], r["ticker"], day, r["option_type"],
                                       r["strike"], entry_minute, exit_minute, r["entry_price"],
                                       r["exit_price"], r["exit_reason"]))
    return fill_gap.attach_spot_then(rows), fills


def _held_quote_inputs(con: sqlite3.Connection, since: date, until: date) -> list:
    """The held shadow contracts' logged quotes (held_quote_snapshots, opt-in via
    settings.yaml log_held_quotes), 0DTE only - the real bars are fetched for
    contracts expiring that day. Empty for a database without the table."""
    if not con.execute("SELECT 1 FROM sqlite_master WHERE type = 'table' "
                       "AND name = 'held_quote_snapshots'").fetchone():
        return []
    quotes = []
    for r in con.execute("SELECT ticker, timestamp, option_type, strike, expiration, spot, "
                         "raw_bid, raw_ask, bid, ask FROM held_quote_snapshots "
                         "WHERE timestamp >= ? ORDER BY timestamp, id", (since.isoformat(),)):
        day, minute = fill_gap.minute_of(r["timestamp"])
        raw_bid, raw_ask = r["raw_bid"], r["raw_ask"]
        if (r["ticker"] not in TICKERS or day > until or r["expiration"] != day.isoformat()
                or not (0 <= minute < fill_gap.CLOSE)
                or not raw_bid or not raw_ask or raw_ask < raw_bid):
            continue
        bid, ask = r["bid"], r["ask"]
        lab_mid = (bid + ask) / 2 if bid and ask and ask >= bid else None
        quotes.append(fill_gap.HeldQuote(r["ticker"], day, minute, r["option_type"],
                                         float(r["strike"]), r["spot"],
                                         (raw_bid + raw_ask) / 2, lab_mid))
    return quotes


def _fill_gap_bars(cache: Path, needs: dict, keys, fetch: bool) -> dict:
    """{(ticker, day): {(side, strike): {minute: vwap}}} from history/fill_gap/,
    one JSON file per ticker-day; a day is (re)fetched when it lacks a needed
    contract."""
    folder = cache / "fill_gap"
    folder.mkdir(parents=True, exist_ok=True)
    bars = {}
    for (ticker, day), contracts in sorted(needs.items(), key=lambda kv: (kv[0][1], kv[0][0])):
        path = folder / f"{ticker}_{day.isoformat()}.json"
        stored = json.loads(path.read_text(encoding="utf-8")) if path.exists() else None
        have = {(s, float(k)) for s, k in stored["contracts"]} if stored else set()
        if fetch and not contracts <= have:
            wanted = contracts | have
            rows = option_history.fetch_day(ticker, day, wanted, keys)
            stored = {"contracts": sorted([s, k] for s, k in wanted), "bars": rows}
            temp = path.with_suffix(".part")
            temp.write_text(json.dumps(stored), encoding="utf-8")
            temp.replace(path)
        if stored:
            day_bars = defaultdict(dict)
            for side, strike, minute, vwap, _ in stored["bars"]:
                day_bars[(side, float(strike))][int(minute)] = vwap
            bars[(ticker, day)] = dict(day_bars)
    return bars


def cmd_fillgap(config: dict, since: str, fetch: bool, report: str | None) -> None:
    """The lab's paper fills against real option trades (analytics.fill_gap)."""
    db, cache = _paths(config)
    until = date.today() - timedelta(days=1)    # the free plan serves up to yesterday
    with _connect_ro(db) as con:
        rows, fills = _fill_gap_inputs(con, date.fromisoformat(since), until)
        held = _held_quote_inputs(con, date.fromisoformat(since), until)
    needs = fill_gap.contracts_needed(rows, fills, held)
    keys = history.load_keys(Path(db).parent) if fetch else None
    print(f"{len(rows)} quote rows, {len(fills)} closed 0DTE lab fills and {len(held)} "
          f"held-contract quotes since {since}; real bars for {len(needs)} ticker-days"
          + (" (fetching what's missing)" if fetch else ""))
    bars = _fill_gap_bars(cache, needs, keys, fetch)
    qg = fill_gap.quote_gaps(rows, bars)
    fg, missing = fill_gap.fill_gaps(fills, bars)
    hg = fill_gap.held_gaps(held, bars)
    text = "\n".join(fill_gap.report_lines(qg, fg, missing) + fill_gap.held_report_lines(hg))
    print(text)
    if report:
        Path(report).write_text(text + "\n", encoding="utf-8")
        print(f"\nWrote {report}")


# --- the 200-EMA short-0DTE replay (docs/superpowers/specs/2026-12-10-ema-short-0dte-design.md) ---

EMA_FROM = date(2024, 2, 16)
EMA_END = date(2026, 12, 9)
EMA_DIR = "ema_short"


def _ema_days(cache: Path, ticker: str) -> list[tuple]:
    """[(day, {minute: close}, in_window)] for every raw session, oldest first.
    The EMA runs over all of them; only complete sessions in the window, with a
    session before them, are traded."""
    raw = history.load_bars(history.raw_dir(cache), ticker)
    if not raw:
        raise SystemExit(f"No raw {ticker} bars - run: python research.py emashort --fetch")
    out = []
    for i, s in enumerate(session_lab.sessions_from_bars(raw)):
        closes = {m: b.close for m, b in s.bars.items()}
        out.append((s.day, closes, i > 0 and s.complete() and EMA_FROM <= s.day <= EMA_END))
    return out


def _drawdown(values: list[float]) -> float:
    peak = total = worst = 0.0
    for v in values:
        total += v
        peak = max(peak, total)
        worst = min(worst, total - peak)
    return worst


def cmd_emashort(config: dict, fetch: bool, report: str | None) -> None:
    db, cache = _paths(config)
    root = cache / EMA_DIR
    if fetch:
        keys = history.load_keys(Path(db).parent)
        for ticker in TICKERS:
            history.update_cache(history.raw_dir(cache), ticker, keys, EMA_END,
                                 first_year=OPTIONS_FROM.year, adjustment="raw")
        print(f"Fetching 0DTE option minute bars into {option_history.options_dir(root)}")
        for ticker in TICKERS:
            needs = {d: ema_short.contracts_needed(c) for d, c, ok in _ema_days(cache, ticker) if ok}
            n = option_history.update_cache(root, ticker, needs, keys)
            print(f"  {ticker}: {n} new days ({len(needs)} sessions in the window)")
    spreads_path = option_history.options_dir(cache) / SPREADS_FILE
    h = {t: max(v.values()) for t, v in json.loads(spreads_path.read_text(encoding="utf-8"))["h"].items()}
    fees = round_trip_fees(1, config.get("costs"))
    floor = ema_short.FLOOR
    lines = [f"Window: {EMA_FROM} .. {EMA_END}. Half-spread h: QQQ ${h['QQQ']}, SPY ${h['SPY']}. "
             f"Fees ${fees:.2f} a position (round trip). One contract. Pass: t >= {floor}, every year > 0.", ""]
    years = " | ".join(str(y) for y in option_replay.YEARS)
    table = ["| Ticker | Days | $/day | t | " + years + " | $/day at 3h | $/day at h=0 | Verdict |",
             "|---|---|---|---|" + "---|" * len(option_replay.YEARS) + "---|---|---|"]
    detail = ["| Ticker | Winning days | Positions/day (median / 90th) | Worst day | Worst 5% of days (mean) | "
              "Deepest drawdown | Return on margin/day | Random side $/day (t) | Skipped entries | "
              "Earlier-bar buy-backs |", "|---|---|---|---|---|---|---|---|---|---|"]
    coverage = ["| Ticker | Year | Unusable | Sessions | Kept |", "|---|---|---|---|---|"]
    for ticker in TICKERS:
        days = _ema_days(cache, ticker)
        emas = ema_short.ema_series([(d, c) for d, c, _ in days])
        legbars = option_history.load_legbars(root, ticker)
        runs = {m: {} for m in (1, 3, 0)}
        coin, rng = {}, random.Random(ema_short.COIN_SEED)
        sessions = {y: 0 for y in option_replay.YEARS}
        unusable = {y: 0 for y in option_replay.YEARS}
        for day, closes, ok in days:
            if not ok:
                continue
            sessions[day.year] += 1
            bars = legbars.get(day, {})
            base = ema_short.simulate_day(closes, emas[day], bars, h[ticker], fees)
            if not base.usable:
                unusable[day.year] += 1
                continue
            runs[1][day] = base
            for mult in (3, 0):
                runs[mult][day] = ema_short.simulate_day(closes, emas[day], bars, h[ticker] * mult, fees)
            coin[day] = ema_short.simulate_day(closes, emas[day], bars, h[ticker], fees, coin=rng)
        dropped = {y for y in option_replay.YEARS if sessions[y] and unusable[y] > 0.20 * sessions[y]}
        for y in option_replay.YEARS:
            coverage.append(f"| {ticker} | {y} | {unusable[y]} | {sessions[y]} | {'no' if y in dropped else 'yes'} |")
        keep = {d for d in runs[1] if d.year not in dropped}
        daily = {m: {d: runs[m][d].pnl for d in keep} for m in runs}
        if len(keep) < 400:
            table.append(f"| {ticker} | {len(keep)} | - | - | " + " | " * len(option_replay.YEARS)
                         + " - | - | too few usable days |")
            continue
        s = option_replay.summarize(daily[1])
        s3, s0 = (option_replay.summarize(daily[m])["mean"] for m in (3, 0))
        v = ema_short.verdict(s["mean"], s["t"], all(y["mean"] is not None and y["mean"] > 0
                                                     for y in s["years"].values()), s3)
        table.append(f"| {ticker} | {s['days']} | {s['mean']:+.2f} | {s['t']:+.2f} | "
                     + " | ".join(f"{y['mean']:+.2f} ({y['days']})" if y["mean"] is not None else "-"
                                  for y in s["years"].values())
                     + f" | {s3:+.2f} | {s0:+.2f} | **{v}** |")
        ordered = [daily[1][d] for d in sorted(keep)]
        counts = sorted(len(runs[1][d].positions) for d in keep)
        worst = sorted(ordered)[:max(1, len(ordered) // 20)]
        opening = {d: c[min(c)] for d, c, _ in days}       # the 09:30 bar's close
        rom = [runs[1][d].pnl / ema_short.margin(opening[d], runs[1][d].positions[0].sell) for d in keep]
        c = option_replay.summarize({d: coin[d].pnl for d in keep})
        detail.append(f"| {ticker} | {sum(v > 0 for v in ordered) / len(ordered):.0%} | "
                      f"{statistics.median(counts):.0f} / {counts[int(0.9 * (len(counts) - 1))]} | "
                      f"{min(ordered):+,.0f} | {statistics.fmean(worst):+,.0f} | {_drawdown(ordered):+,.0f} | "
                      f"{statistics.fmean(rom) * 100:+.3f}% | {c['mean']:+.2f} ({c['t']:+.2f}) | "
                      f"{sum(runs[1][d].skips for d in keep)} | {sum(runs[1][d].fallbacks for d in keep)} |")
    lines += ["Coverage:", ""] + coverage + ["", "## Results ($ per day, one contract, net of spread and fees)",
                                             ""] + table + ["", "## Descriptive", ""] + detail
    text = "\n".join(lines)
    print(text)
    if report:
        Path(report).write_text(text + "\n", encoding="utf-8")
        print(f"\nWrote {report}")


def _replay_1030(config: dict, cache: Path) -> tuple[dict, dict, dict, date]:
    """({mult: {(ticker, day): (call, put)}} bought at 10:30 with today's exits on
    real prices, full adjusted sessions, coverage, first day). The coverage check
    stops the run before any result."""
    h = json.loads((option_history.options_dir(cache) / SPREADS_FILE).read_text(encoding="utf-8"))["h"]
    fees = round_trip_fees(1, config.get("costs"))
    days, full = _replay_sessions(cache)
    legbars = {t: option_history.load_legbars(cache, t) for t in TICKERS}
    with_bars = {t: {d for d, legs in legbars[t].items() if any(legs.values())} for t in TICKERS}
    start = min(with_bars["SPY"] & with_bars["QQQ"])
    complete = {t: {d for d in days[t] if d >= start} for t in TICKERS}
    good = {t: {d for d in complete[t]
                if option_replay.usable(legbars[t].get(d, {}), days[t][d][1], days[t][d][2])}
            for t in TICKERS}
    cov = option_replay.coverage(good, complete)
    if not cov["enough"]:
        raise SystemExit("COVERAGE CHECK FAILED - no results computed")

    trades = {m: {} for m in option_replay.STRESS}          # {mult: {(ticker, day): (call, put)}}
    for ticker, kept in cov["kept"].items():
        for day in kept:
            strike = option_replay.nearest_strike(days[ticker][day][2])
            for mult in option_replay.STRESS:
                pair = tuple(option_replay.single_trade(
                    legbars[ticker][day].get((side, strike), {}), side, 60, option_replay.E0,
                    h[ticker]["1030"] * mult, h[ticker]["exit"] * mult, fees) for side in ("call", "put"))
                if None not in pair:
                    trades[mult][(ticker, day)] = pair
    return trades, full, cov, start


def cmd_strongmorning(config: dict, report: str | None) -> None:
    """trail30@10:30 with the three pre-registered filters, on the replay's data."""
    _, cache = _paths(config)
    trades, full, cov, start = _replay_1030(config, cache)
    fees = round_trip_fees(1, config.get("costs"))
    raw_scores = intraday_lab.build_signals_at(full, 60)
    scores = strong_morning.variants(raw_scores)

    def rows(test: str, mult: int = 1) -> dict:
        """{(ticker, day): (net, excess over the coin)} of the trades a rule takes."""
        out = {}
        for key, (call, put) in trades[mult].items():
            score = (scores.get(key) or {}).get(test)
            if score:
                net = (call if score > 0 else put).ret_pct
                out[key] = (net, net - (call.ret_pct + put.ret_pct) / 2)
        return out

    def summary(values: dict, i: int) -> dict:
        return option_replay.summarize(option_replay.per_day({k: v[i] for k, v in values.items()}))

    # --- the same rules on the simulated label, 2016-2023 (excess only) ---------------------
    calibration, vix = _load_calibration(cache), history.load_vix(cache)
    first, last = strong_morning.EARLY_YEARS
    early_sessions = {t: [s for s in ss if first <= s.day.year <= last] for t, ss in full.items()}
    labels = intraday_lab.build_labels_at(
        early_sessions, 60,
        lambda t, d: calibration["k"][t] * vix[d][0] / 100.0 if d in vix else None,
        option_replay.E0, calibration["half_spread"], fees=fees)
    names = (strong_morning.BASE,) + strong_morning.TESTS
    early = {}
    for name in names:
        excess = [d["excess"] for d in session_lab.daily_outcomes(scores, labels, name, 1).values()]
        early[name] = (_mean(excess), session_lab._t(excess), len(excess))

    base = rows(strong_morning.BASE)
    years = " | ".join(str(y) for y in option_replay.YEARS)
    lines = [f"Real option prices, {start} .. {option_replay.END}, {cov['days']} usable days; "
             f"floor t = {strong_morning.FLOOR:.2f}. trail30 is today's rule.", "",
             f"| Rule | Days | Trades | Excess/trade | t | {years} | Net/trade | Net at 3h | Net at h=0 | "
             f"Win % | 2016-2023 simulated excess (t, days) | Verdict |",
             "|---|---|---|---|---|" + "---|" * len(option_replay.YEARS) + "---|---|---|---|---|---|"]
    for name in names:
        r = rows(name)
        excess, net = summary(r, 1), summary(r, 0)
        verdict = ("today's rule" if name == strong_morning.BASE else
                   strong_morning.verdict(excess, net, early[name][0], early[strong_morning.BASE][0]))
        mean, t, n = early[name]
        lines.append(f"| {name} | {excess['days']} | {len(r)} | {_pct(excess['mean'])} | {excess['t']:+.2f} | "
                     f"{_years(excess)} | {_pct(net['mean'])} | {_pct(summary(rows(name, 3), 0)['mean'])} | "
                     f"{_pct(summary(rows(name, 0), 0)['mean'])} | "
                     f"{100 * sum(v[0] > 0 for v in r.values()) / len(r):.0f} | "
                     f"{_pct(mean)} ({t:+.2f}, {n}) | **{verdict}** |")
    lines += ["", "Descriptive: the trades each filter keeps against the ones it skips (net per trade).", "",
              "| Rule | Kept | Skipped | Difference t | Kept, SPY | Kept, QQQ |", "|---|---|---|---|---|---|"]
    for name in strong_morning.TESTS:
        r = rows(name)
        kept_days = option_replay.per_day({k: v[0] for k, v in r.items()})
        skipped = option_replay.per_day({k: v[0] for k, v in base.items() if k not in r})
        cells = " | ".join(f"{_pct(_mean(v[0] for (t, _), v in r.items() if t == ticker))} "
                           f"({sum(t == ticker for t, _ in r)})" for ticker in ("SPY", "QQQ"))
        lines.append(f"| {name} | {_pct(_mean(kept_days.values()))} | {_pct(_mean(skipped.values()))} | "
                     f"{_fmt(strong_morning.welch(list(kept_days.values()), list(skipped.values())), '+.2f')} | "
                     f"{cells} |")
    text = "\n".join(lines)
    print(text)
    if report:
        Path(report).write_text(text + "\n", encoding="utf-8")
        print(f"\nWrote {report}")


MODEL_FILE = Path(__file__).parent / "analytics" / "learned_morning_model.json"


def _learned_inputs(full: dict, cache: Path) -> dict:
    """{(ticker, day): the model's nine inputs at 10:30}, days with all nine."""
    days = [s.day for s in full["SPY"] if s.complete()]
    spy = {}
    for s in full["SPY"]:
        price = option_sim.spot_at(s.path(), 60) if s.complete() else None
        if price:
            spy[s.day] = price / s.bars[0].open - 1
    moves = {}
    for symbol in learned_morning.SYMBOLS:
        bars = history.load_bars(history.market30_dir(cache), symbol)
        if not bars:
            raise SystemExit(f"No {symbol} bars - run: python research.py learnedmorning fetch")
        moves[symbol] = learned_morning.moves_since_open(bars)
    market = learned_morning.market_inputs(moves, spy, days)
    out = {}
    for (ticker, day), own in intraday_lab.build_signals_at(full, 60).items():
        x = learned_morning.input_row(own, market.get(day))
        if x is not None:
            out[(ticker, day)] = x
    return out


def _learned_fetch(config: dict) -> None:
    from concurrent.futures import ThreadPoolExecutor
    db, cache = _paths(config)
    keys, target = history.load_keys(Path(db).parent), history.market30_dir(cache)
    with ThreadPoolExecutor(2) as pool:         # 4 ran into Alpaca's rate limit
        list(pool.map(lambda s: history.update_cache(target, s, keys, date.today(), timeframe="30Min"),
                      learned_morning.SYMBOLS))


def _learned_train(config: dict) -> None:
    """Fits on 2016-2023 (simulated label) and saves the model. Never reads an
    option price or a session after 2023."""
    _, cache = _paths(config)
    last = learned_morning.TRAIN_YEARS[-1]
    full = {t: [s for s in session_lab.sessions_from_bars(history.load_bars(cache, t)) if s.day.year <= last]
            for t in TICKERS}
    calibration, vix = _load_calibration(cache), history.load_vix(cache)
    labels = intraday_lab.build_labels_at(
        full, 60, lambda t, d: calibration["k"][t] * vix[d][0] / 100.0 if d in vix else None,
        option_replay.E0, calibration["half_spread"], fees=round_trip_fees(1, config.get("costs")))
    inputs = _learned_inputs(full, cache)
    rows = [learned_morning.Row(t, d, x, (labels[(t, d)]["call"] - labels[(t, d)]["put"]) / 2)
            for (t, d), x in sorted(inputs.items(), key=lambda i: (i[0][1], i[0][0])) if (t, d) in labels]
    own = slice(0, len(learned_morning.OWN))
    model, small = learned_morning.fit(rows), learned_morning.fit(rows, own)

    def excess(scores: dict) -> tuple:
        """(mean, t, days) of following a score, one value a day."""
        r = {(r.ticker, r.day): (r.y if scores[(r.ticker, r.day)] > 0 else -r.y)
             for r in rows if scores[(r.ticker, r.day)]}
        daily = list(option_replay.per_day(r).values())
        return _mean(daily), session_lab._t(daily), len(daily)

    held_out = learned_morning.out_of_year(rows, model["penalty"])
    checks = {"trail30": excess({(r.ticker, r.day): r.x[0] for r in rows}),
              "model, confident days": excess({k: learned_morning.decide(p) for k, p in held_out.items()}),
              "model, every day": excess(held_out),
              "own inputs only, every day": excess(learned_morning.out_of_year(rows, small["penalty"], own))}
    MODEL_FILE.write_text(json.dumps({
        "inputs": learned_morning.INPUTS, "penalty": model["penalty"], "weights": model["weights"],
        "own_penalty": small["penalty"], "own_weights": small["weights"],
        "trained_on": [rows[0].day.isoformat(), rows[-1].day.isoformat()], "rows": len(rows),
        "early": checks["model, confident days"][0], "early_trail30": checks["trail30"][0]}, indent=2) + "\n",
        encoding="utf-8")
    print(f"{len(rows)} ticker-days, {rows[0].day} .. {rows[-1].day}; penalty {model['penalty']}")
    print("squared error by penalty (predicting nothing = %.2f): " % model["nothing"]
          + ", ".join(f"{k}: {v:.2f}" for k, v in model["errors"].items()))
    print("weights: " + ", ".join(f"{n} {w:+.2f}" for n, w in zip(learned_morning.INPUTS, model["weights"])))
    for name, (mean, t, n) in checks.items():
        print(f"2016-2023, held-out year, {name}: excess {_pct(mean)} (t {t:+.2f}, {n} days)")
    print(f"Saved {MODEL_FILE}")


def _learned_exam(config: dict, report: str | None) -> None:
    """The committed model on real option prices, once."""
    _, cache = _paths(config)
    model = json.loads(MODEL_FILE.read_text(encoding="utf-8"))
    trades, full, cov, start = _replay_1030(config, cache)
    inputs = _learned_inputs(full, cache)
    predicted = {k: learned_morning.predict(model["weights"], x) for k, x in inputs.items()}
    rules = {"trail30 (today's rule)": {k: x[0] for k, x in inputs.items()},
             "Model, confident days": {k: learned_morning.decide(p) for k, p in predicted.items()},
             "Model, every day": predicted,
             "Own inputs only, every day": {k: learned_morning.predict(model["own_weights"], x)
                                            for k, x in inputs.items()}}

    def rows(scores: dict, mult: int = 1) -> dict:
        out = {}
        for key, (call, put) in trades[mult].items():
            if scores.get(key):
                net = (call if scores[key] > 0 else put).ret_pct
                out[key] = (net, net - (call.ret_pct + put.ret_pct) / 2)
        return out

    def summary(values: dict, i: int) -> dict:
        return option_replay.summarize(option_replay.per_day({k: v[i] for k, v in values.items()}))

    seen = [abs(predicted[k]) for k in trades[1] if k in predicted]
    years = " | ".join(str(y) for y in option_replay.YEARS)
    lines = [f"Real option prices, {start} .. {option_replay.END}, {cov['days']} usable days; floor t = "
             f"{learned_morning.FLOOR:.2f}. Confident = |prediction| >= {learned_morning.HURDLE}; over "
             f"{len(seen)} ticker-days the largest was {max(seen):.2f}, the median "
             f"{statistics.median(seen):.2f}.", "",
             f"| Rule | Days | Trades | Excess/trade | t | {years} | Net/trade | Net at 3h | Net at h=0 | "
             f"SPY net | QQQ net | Verdict |",
             "|---|---|---|---|---|" + "---|" * len(option_replay.YEARS) + "---|---|---|---|---|---|"]
    for name, scores in rules.items():
        r = rows(scores)
        excess, net = summary(r, 1), summary(r, 0)
        verdict = (learned_morning.verdict(excess, net, model["early"], model["early_trail30"])
                   if name == "Model, confident days" else "descriptive")
        if not r:
            lines.append(f"| {name} | 0 | 0 | - | - |" + " - (0) |" * len(option_replay.YEARS)
                         + f" - | - | - | - | - | **{verdict}** |")
            continue
        by_ticker = " | ".join(_pct(_mean(v[0] for (t, _), v in r.items() if t == x)) for x in TICKERS)
        lines.append(f"| {name} | {excess['days']} | {len(r)} | {_pct(excess['mean'])} | {excess['t']:+.2f} | "
                     f"{_years(excess)} | {_pct(net['mean'])} | {_pct(summary(rows(scores, 3), 0)['mean'])} | "
                     f"{_pct(summary(rows(scores, 0), 0)['mean'])} | {by_ticker} | **{verdict}** |")
    text = "\n".join(lines)
    print(text)
    if report:
        Path(report).write_text(text + "\n", encoding="utf-8")


def cmd_learnedmorning(config: dict, step: str, report: str | None) -> None:
    if step == "fetch":
        _learned_fetch(config)
    elif step == "train":
        _learned_train(config)
    else:
        _learned_exam(config, report)


def cmd_alldayshares(config: dict, report: str | None) -> None:
    """The pre-registered all-day trend rule on SPY and QQQ shares."""
    ads = all_day_shares
    _, cache = _paths(config)
    sessions = {t: [s for s in session_lab.sessions_from_bars(history.load_bars(cache, t)) if s.day <= ads.END]
                for t in TICKERS}
    runs = {step: {t: ads.replay(ss, step) for t, ss in sessions.items()} for step in (ads.STEP, 5)}

    def daily(days: dict, value) -> dict:
        """{day: value averaged over the tickers}."""
        return option_replay.per_day({(t, d.day): value(d) for t, ds in days.items() for d in ds})

    def cell(series: dict) -> str:
        """bp a day (t)."""
        v = list(series.values())
        return f"{_mean(v) * 1e4:+.2f} ({session_lab._t(v):+.2f})"

    def sided(side: int):
        return lambda d: sum(x.gross - 2 * ads.COST_BPS / 1e4 for x in d.trades if x.side == side)

    def drawdown(series: dict) -> float:
        """Deepest fall of the compounded curve, %."""
        equity = peak = 1.0
        worst = 0.0
        for day in sorted(series):
            equity *= 1 + series[day]
            peak = max(peak, equity)
            worst = min(worst, equity / peak - 1)
        return worst * 100

    main_run = runs[ads.STEP]
    net = {bps: daily(main_run, lambda d, b=bps: d.net(b)) for bps in ads.COSTS}
    base = net[ads.COST_BPS]
    after = {d: v for d, v in base.items() if d >= ads.PUBLISHED}
    verdict = ads.verdict(_mean(base.values()), session_lab._t(list(base.values())), _mean(after.values()),
                          _mean(net[ads.STRESS_BPS].values()))
    lines = [f"SPY and QQQ shares, {min(base)} .. {max(base)}, {len(base)} days ({len(after)} after publication). "
             f"bp of the position a day, net of {ads.COST_BPS} bp a side unless noted; t in brackets.", "",
             f"**Verdict: {verdict}**", "",
             "| Cost a side | Whole window | After publication |", "|---|---|---|"]
    for bps, series in net.items():
        lines.append(f"| {bps} bp | {cell(series)} | {cell({d: v for d, v in series.items() if d >= ads.PUBLISHED})} |")
    periods = [(n, lambda d, a=a, b=b: a <= d.year <= b) for n, a, b in session_lab.PERIODS]
    lines += ["", "| Descriptive | Whole window | " + " | ".join(n for n, _ in periods) + " |",
              "|---|---|" + "---|" * len(periods)]
    rows = {"Bot, SPY + QQQ, net": base, "Bot, before costs": net[0.0]}
    rows.update({f"Bot, {t}, net": daily({t: main_run[t]}, lambda d: d.net(ads.COST_BPS)) for t in TICKERS})
    rows.update({"Long side, net": daily(main_run, sided(1)), "Short side, net": daily(main_run, sided(-1)),
                 "Checking every 5 minutes, net": daily(runs[5], lambda d: d.net(ads.COST_BPS)),
                 "Checking every 5 minutes, before costs": daily(runs[5], lambda d: d.net(0)),
                 "Buy the open, sell the close (no costs)": daily(main_run, lambda d: d.open_to_close)})
    for name, series in rows.items():
        lines.append(f"| {name} | {cell(series)} | " + " | ".join(
            cell({d: v for d, v in series.items() if keep(d)}) for _, keep in periods) + " |")
    lines += ["", "| Trades | A day per ticker | Days with none | Win rate | Average win | Average loss |",
              "|---|---|---|---|---|---|"]
    for step, run in runs.items():
        days = [d for ds in run.values() for d in ds]
        got = [(x.gross - 2 * ads.COST_BPS / 1e4) * 100 for d in days for x in d.trades]
        lines.append(f"| Every {step} minutes | {len(got) / len(days):.2f} | "
                     f"{sum(not d.trades for d in days) / len(days):.0%} | {sum(g > 0 for g in got) / len(got):.0%} | "
                     f"{_mean(g for g in got if g > 0):+.2f}% | {_mean(g for g in got if g <= 0):+.2f}% |")
    hold = {}
    for t, ss in sessions.items():
        closes = [(s.day, s.last_close()) for s in ss]
        hold.update({(t, d): c / before - 1 for (_, before), (d, c) in zip(closes, closes[1:]) if d >= min(base)})
    hold = option_replay.per_day(hold)
    lines += ["", "| $10,000, compounded | A year | Volatility a year | Sharpe | Deepest fall | Worst day |",
              "|---|---|---|---|---|---|"]
    for name, series in (("Bot, net", base), ("Bot after publication, net", after), ("Buy and hold", hold),
                         ("Buy and hold after publication", {d: v for d, v in hold.items() if d >= ads.PUBLISHED})):
        v = list(series.values())
        year = math.prod(1 + x for x in v) ** (252 / len(v)) - 1
        lines.append(f"| {name} | {year:+.1%} | {statistics.stdev(v) * 252 ** .5:.1%} | "
                     f"{_mean(v) / statistics.stdev(v) * 252 ** .5:+.2f} | {drawdown(series):.1f}% | {min(v):+.1%} |")
    text = "\n".join(lines)
    print(text)
    if report:
        Path(report).write_text(text + "\n", encoding="utf-8")


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    sub = parser.add_subparsers(dest="command", required=True)
    sub.add_parser("calibrate")
    sub.add_parser("validate-label")
    fetch = sub.add_parser("fetch")
    fetch.add_argument("--premarket", action="store_true",
                       help="the 04:00-09:30 bars, into history/premarket/")
    fetch.add_argument("--options", action="store_true",
                       help="0DTE option minute bars for the real-price replay")
    sub.add_parser("calibrate-options", help="half-spreads for the real-price replay")
    realprice = sub.add_parser("realprice", help="the pre-registered real-price replay")
    realprice.add_argument("--report", default=None, help="also write the tables to this file")
    run = sub.add_parser("run")
    run.add_argument("--report", default=None, help="also write the tables to this file")
    intraday = sub.add_parser("intraday", help="later decision times + weekday/event slices")
    intraday.add_argument("--report", default=None, help="also write the tables to this file")
    oos = sub.add_parser("oos", help="the passed signals on new data only")
    oos.add_argument("--since", default=OOS_SINCE, help="first session to score (YYYY-MM-DD)")
    oos.add_argument("--no-fetch", action="store_true", help="use the cached bars as they are")
    oos.add_argument("--push", action="store_true", help="also push the summary to subscribed devices")
    pre = sub.add_parser("premarket", help="the pre-registered premarket tests")
    pre.add_argument("--report", default=None, help="also write the tables to this file")
    shares = sub.add_parser("shares", help="the morning signals on the share itself")
    shares.add_argument("--report", default=None, help="also write the tables to this file")
    fillgap = sub.add_parser("fillgap", help="the lab's fills vs real option trades")
    fillgap.add_argument("--since", default=FILL_GAP_SINCE, help="first session (YYYY-MM-DD)")
    fillgap.add_argument("--no-fetch", action="store_true", help="use the cached real bars only")
    fillgap.add_argument("--report", default=None, help="also write the tables to this file")
    ema = sub.add_parser("emashort", help="the pre-registered 200-EMA short-0DTE replay")
    ema.add_argument("--fetch", action="store_true", help="top up raw bars and fetch the option bars first")
    ema.add_argument("--report", default=None, help="also write the tables to this file")
    strong = sub.add_parser("strongmorning", help="the pre-registered strong-morning filters")
    strong.add_argument("--report")
    learned = sub.add_parser("learnedmorning", help="the pre-registered 10:30 model with market inputs")
    learned.add_argument("step", choices=("fetch", "train", "exam"))
    learned.add_argument("--report")
    all_day = sub.add_parser("alldayshares", help="the pre-registered all-day trend rule on shares")
    all_day.add_argument("--report")
    labstats = sub.add_parser("labstats", help="what moved the lab's trades")
    labstats.add_argument("--since", default=None, help="first entry date (default: honest-fill cutover)")
    args = parser.parse_args()
    config = load_settings()
    if args.command == "calibrate":
        cmd_calibrate(config)
    elif args.command == "validate-label":
        cmd_validate(config)
    elif args.command == "fetch" and args.options:
        cmd_fetch_options(config)
    elif args.command == "fetch":
        cmd_fetch(config, args.premarket)
    elif args.command == "calibrate-options":
        cmd_calibrate_options(config)
    elif args.command == "realprice":
        cmd_realprice(config, args.report)
    elif args.command == "intraday":
        cmd_intraday(config, args.report)
    elif args.command == "premarket":
        cmd_premarket(config, args.report)
    elif args.command == "shares":
        cmd_shares(config, args.report)
    elif args.command == "fillgap":
        cmd_fillgap(config, args.since, not args.no_fetch, args.report)
    elif args.command == "emashort":
        cmd_emashort(config, args.fetch, args.report)
    elif args.command == "strongmorning":
        cmd_strongmorning(config, args.report)
    elif args.command == "learnedmorning":
        cmd_learnedmorning(config, args.step, args.report)
    elif args.command == "alldayshares":
        cmd_alldayshares(config, args.report)
    elif args.command == "labstats":
        cmd_labstats(config, args.since)
    elif args.command == "oos":
        cmd_oos(config, args.since, not args.no_fetch, args.push)
    else:
        cmd_run(config, args.report)


if __name__ == "__main__":
    main()
