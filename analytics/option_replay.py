"""Real-price replay: the pre-registered 12 tests on real SPY/QQQ 0DTE option
minute bars (Alpaca), instead of the Black-Scholes label.

Spec (frozen before any option price was fetched):
docs/superpowers/specs/2026-12-06-real-price-replay-design.md.

Time is minutes since the 09:30 open, as everywhere in the research code. A
signal decided at minute m uses share bars up to m-1; the trade enters on the
option bar STARTING at m. A leg's price in a minute is that bar's VWAP.
A leg's bars are {minute: vwap}.

Pure functions over plain data; research.py does the fetching and printing.
"""
import math
import statistics
from collections import defaultdict
from dataclasses import dataclass
from datetime import date

from analytics import session_lab
from paper_trading.engine import evaluate_exit
from paper_trading.models import Position

CLOSE = 390                 # 16:00
ENTRY_GRACE = 3             # no bar at the entry minute: take the first one up to 3 minutes later
FRESH = 5                   # exits are checked only when every leg printed in the last 5 minutes
CUTOFF_WINDOW = 5           # cutoff: that bar, else the latest of the 5 before, else the first of the 5 after
END = date(2026, 12, 4)     # the window's last session (the plan was committed on 2026-12-06)
YEARS = (2024, 2025, 2026)
TESTS = 12
FLOOR = session_lab.noise_floor(TESTS)          # ~2.23
MIN_DAYS = 400              # coverage check: fewer usable days than this -> no results
MAX_YEAR_LOSS = 0.20        # a ticker losing more than this share of a year's sessions drops that year
STRESS = (1, 3, 0)          # half-spread multipliers: the base, the stress test, the optimistic bound

E0 = {"profit_target_pct": 50, "stop_loss_pct": -35, "trailing_activate_pct": 40,
      "trailing_stop_pct": 20, "late_session_minutes": 90, "late_session_stop_pct": -20,
      "time_cutoff_minutes_before_close": 30, "reversal_confidence_pct": 101}
EXIT_SETS = {
    "E0": E0,
    "E1": {"time_cutoff_minutes_before_close": 30, "reversal_confidence_pct": 101},     # hold
    "E2": {**E0, "time_cutoff_minutes_before_close": 270},                           # out at 11:30
    "E3": {"profit_target_pct": 50, "time_cutoff_minutes_before_close": 30,           # target only
           "reversal_confidence_pct": 101},
}
EXIT_NAMES = {"E1": "hold to 15:30", "E2": "out at 11:30", "E3": "target only"}

# (test name, signal key, entry minute)
DIRECTION_TESTS = (("gap_behaviour@10:00", "gap_behaviour", 30),
                   ("orb15@10:00", "orb15", 30),
                   ("trail30@10:30", "trail30", 60),
                   ("orb15@10:30", "orb15_1030", 60),
                   ("confirmed@10:30", "confirmed", 60))
EXIT_SIGNAL = "trail30"
SELL_MINUTE = 60
SELL_TESTS = ("C1 iron butterfly, held", "C2 iron butterfly, managed",
              "C3 iron condor, held", "C4 credit spread with trail30, held")


# --- contracts -------------------------------------------------------------------------

def occ_symbol(ticker: str, day: date, side: str, strike: float) -> str:
    """SPY240216C00500000: root, yymmdd expiry, C/P, strike x 1000 in 8 digits."""
    return f"{ticker}{day:%y%m%d}{'C' if side == 'call' else 'P'}{int(round(strike * 1000)):08d}"


def nearest_strike(price: float) -> float:
    """The listed $1 strike nearest the price (halves round up)."""
    return float(math.floor(price + 0.5))


def wing_width(spot: float) -> float:
    """W = 1% of the share price, rounded to the nearest $1."""
    return max(1.0, float(math.floor(0.01 * spot + 0.5)))


def structure_strikes(spot_1030: float) -> dict:
    """Every strike the selling tests use at 10:30."""
    k, w = nearest_strike(spot_1030), wing_width(spot_1030)
    return {"k": k, "w": w,
            "condor_call": nearest_strike(spot_1030 * 1.005),
            "condor_put": nearest_strike(spot_1030 * 0.995),
            "condor_call_wing": nearest_strike(spot_1030 * 1.01),
            "condor_put_wing": nearest_strike(spot_1030 * 0.99)}


def contracts_needed(spot_1000: float, spot_1030: float) -> set:
    """{(side, strike)} a ticker-day needs: the ATM pair at 10:00 and 10:30, the
    butterfly / credit-spread wings, and the condor's four legs."""
    k0, s = nearest_strike(spot_1000), structure_strikes(spot_1030)
    k, w = s["k"], s["w"]
    return {("call", k0), ("put", k0), ("call", k), ("put", k),
            ("call", k + w), ("put", k - w),
            ("call", s["condor_call"]), ("put", s["condor_put"]),
            ("call", s["condor_call_wing"]), ("put", s["condor_put_wing"])}


# --- prices --------------------------------------------------------------------------------

def entry_bar(bars: dict, minute: int) -> tuple[int, float] | None:
    """(minute, vwap) of the entry: the bar at `minute`, else the first up to
    ENTRY_GRACE minutes later. None: the ticker-day is skipped for that test."""
    for m in range(minute, minute + ENTRY_GRACE + 1):
        if m in bars:
            return m, bars[m]
    return None


def cutoff_bar(bars: dict, minute: int, after: int) -> float | None:
    """The price at the time cutoff: the bar at `minute`, else the latest of the
    CUTOFF_WINDOW before it (but after the entry), else the first of the
    CUTOFF_WINDOW after it."""
    if minute in bars:
        return bars[minute]
    for m in range(minute - 1, max(minute - CUTOFF_WINDOW, after + 1) - 1, -1):
        if m in bars:
            return bars[m]
    for m in range(minute + 1, minute + CUTOFF_WINDOW + 1):
        if m in bars:
            return bars[m]
    return None


@dataclass
class Trade:
    ret_pct: float          # % of premium paid (single) or of maximum risk (spreads), net
    pnl: float              # dollars at 1 contract a leg, net of fees
    exit_reason: str
    exit_minute: int
    basis: float = 0.0      # per share: premium paid (single) or maximum risk (spreads)
    fees: float = 0.0       # dollars, all legs


def single_trade(bars: dict, side: str, entry_minute: int, exit_cfg: dict,
                 h_entry: float, h_exit: float, fees: float) -> Trade | None:
    """Buys one option at its entry bar's VWAP + h and runs it through the app's
    own evaluate_exit, marked at VWAP - h. The time cutoff fills by cutoff_bar."""
    first = entry_bar(bars, entry_minute)
    if first is None:
        return None
    m0, vwap = first
    entry = vwap + h_entry
    if entry <= 0:
        return None
    position = Position(
        id=0, ticker="", option_type=side, strike=0.0, expiration="", contracts=1,
        entry_price=entry, cost_basis=entry * 100, entry_composite_score=0.0,
        profit_target_pct=exit_cfg.get("profit_target_pct"),
        stop_loss_pct=exit_cfg.get("stop_loss_pct"), max_price=entry)

    def done(mark: float, reason: str, minute: int) -> Trade:
        pnl = (mark - entry) * 100.0 - fees
        return Trade(pnl / (entry * 100.0) * 100.0, pnl, reason, minute, entry, fees)

    cutoff = CLOSE - exit_cfg.get("time_cutoff_minutes_before_close", 30)
    last, seen = vwap, m0
    for minute in range(m0 + 1, cutoff):
        if minute in bars:
            last, seen = bars[minute], minute
        if minute - seen > FRESH:
            continue
        mark = max(last - h_exit, 0.0)
        position.max_price = max(position.max_price, mark)
        reason = evaluate_exit(position, mark, None, CLOSE - minute, exit_cfg)
        if reason:
            return done(mark, reason, minute)
    price = cutoff_bar(bars, cutoff, after=m0)
    if price is None:
        return None
    return done(max(price - h_exit, 0.0), "time_cutoff", cutoff)


def spread_trade(legs: list, entry_minute: int, width: float, h_entry: float,
                 h_exit: float, fees_per_leg: float, managed: bool = False) -> Trade | None:
    """A defined-risk credit position. legs = [(bars, qty)], qty +1 bought, -1
    sold, one contract each. Sold legs fill at VWAP - h, bought at VWAP + h;
    closing costs sold VWAP + h and returns bought VWAP - h. Return is on the
    maximum risk = width - credit. `managed`: close once the profit reaches 50%
    of the credit or the loss 100% of it; otherwise (and always at the end) the
    15:30 cutoff."""
    entries = [entry_bar(bars, entry_minute) for bars, _ in legs]
    if any(e is None for e in entries):
        return None
    fills = [vwap + h_entry if qty > 0 else vwap - h_entry
             for (_, vwap), (_, qty) in zip(entries, legs)]
    credit = -sum(qty * fill for fill, (_, qty) in zip(fills, legs))
    risk = width - credit
    if credit <= 0 or risk <= 0:
        return None
    fees = fees_per_leg * len(legs)

    def close_cost(prices: list) -> float:
        return sum((p + h_exit) if qty < 0 else -max(p - h_exit, 0.0)
                   for p, (_, qty) in zip(prices, legs))

    def done(prices: list, reason: str, minute: int) -> Trade:
        pnl = (credit - close_cost(prices)) * 100.0 - fees
        return Trade(pnl / (risk * 100.0) * 100.0, pnl, reason, minute, risk, fees)

    start = max(m for m, _ in entries)
    cutoff = CLOSE - 30
    if managed:
        last = [vwap for _, vwap in entries]
        seen = [m for m, _ in entries]
        for minute in range(start + 1, cutoff):
            for i, (bars, _) in enumerate(legs):
                if minute in bars:
                    last[i], seen[i] = bars[minute], minute
            if any(minute - s > FRESH for s in seen):
                continue
            profit = credit - close_cost(last)
            if profit >= 0.5 * credit:
                return done(last, "profit_target", minute)
            if profit <= -credit:
                return done(last, "stop_loss", minute)
    prices = [cutoff_bar(bars, cutoff, after=start) for bars, _ in legs]
    if any(p is None for p in prices):
        return None
    return done(prices, "time_cutoff", cutoff)


# --- one ticker-day --------------------------------------------------------------------------

def usable(legbars: dict, spot_1000: float, spot_1030: float) -> bool:
    """The coverage rule: the ATM call and put each have an entry bar at both
    10:00 and 10:30."""
    k0, k = nearest_strike(spot_1000), nearest_strike(spot_1030)
    return all(entry_bar(legbars.get((side, strike), {}), minute) is not None
               for side in ("call", "put") for strike, minute in ((k0, 30), (k, 60)))


def replay_day(legbars: dict, spot_1000: float, spot_1030: float, scores: dict,
               h: dict, fees: float, mult: float = 1.0) -> dict:
    """Every pre-declared trade on one ticker-day. legbars {(side, strike): bars};
    scores {signal: score or None}; h {'1000', '1030', 'exit'} half-spreads in $,
    scaled by `mult`; fees = round trip per leg. Returns {key: Trade or None}:
      ('atm', minute, side, exit set)       - the coin-flip legs and the signals' trades
      ('sell', test)                        - C1..C4; C4 None when trail30 stands aside
      ('sell_coin',)                        - the C4 coin flip (average of both sides)"""
    he = h["exit"] * mult
    out: dict = {}
    for minute, spot, hkey in ((30, spot_1000, "1000"), (60, spot_1030, "1030")):
        k = nearest_strike(spot)
        sets = ("E0",) if minute == 30 else tuple(EXIT_SETS)
        for side in ("call", "put"):
            bars = legbars.get((side, k), {})
            for name in sets:
                out[("atm", minute, side, name)] = single_trade(
                    bars, side, minute, EXIT_SETS[name], h[hkey] * mult, he, fees)

    s = structure_strikes(spot_1030)
    k, w = s["k"], s["w"]
    hs = h["1030"] * mult

    def leg(side, strike):
        return legbars.get((side, strike), {})

    fly = [(leg("call", k), -1), (leg("put", k), -1), (leg("call", k + w), 1), (leg("put", k - w), 1)]
    out[("sell", SELL_TESTS[0])] = spread_trade(fly, SELL_MINUTE, w, hs, he, fees)
    out[("sell", SELL_TESTS[1])] = spread_trade(fly, SELL_MINUTE, w, hs, he, fees, managed=True)
    condor = [(leg("call", s["condor_call"]), -1), (leg("put", s["condor_put"]), -1),
              (leg("call", s["condor_call_wing"]), 1), (leg("put", s["condor_put_wing"]), 1)]
    condor_width = max(s["condor_call_wing"] - s["condor_call"], s["condor_put"] - s["condor_put_wing"])
    out[("sell", SELL_TESTS[2])] = spread_trade(condor, SELL_MINUTE, condor_width, hs, he, fees)
    bull_put = spread_trade([(leg("put", k), -1), (leg("put", k - w), 1)], SELL_MINUTE, w, hs, he, fees)
    bear_call = spread_trade([(leg("call", k), -1), (leg("call", k + w), 1)], SELL_MINUTE, w, hs, he, fees)
    trail = scores.get(EXIT_SIGNAL)
    out[("sell", SELL_TESTS[3])] = (None if not trail else bull_put if trail > 0 else bear_call)
    out[("sell_coin",)] = (None if bull_put is None or bear_call is None
                           else Trade((bull_put.ret_pct + bear_call.ret_pct) / 2,
                                      (bull_put.pnl + bear_call.pnl) / 2, "coin", SELL_MINUTE))
    return out


# --- per-test observations ------------------------------------------------------------------

def _side(score) -> str | None:
    if not score:
        return None
    return "call" if score > 0 else "put"


def direction_rows(day_trades: dict, scores: dict) -> dict:
    """{test: (net, excess)} for one ticker-day; absent when the signal stands
    aside or a leg can't be replayed."""
    out = {}
    for test, key, minute in DIRECTION_TESTS:
        side = _side(scores.get(key))
        call, put = (day_trades.get(("atm", minute, s, "E0")) for s in ("call", "put"))
        if side is None or call is None or put is None:
            continue
        net = (call if side == "call" else put).ret_pct
        out[test] = (net, net - (call.ret_pct + put.ret_pct) / 2)
    return out


def exit_rows(day_trades: dict, scores: dict) -> dict:
    """{'E1'..'E3': (net Ex - net E0)} on the trail30 side, plus
    {'coin E0'..'coin E3': coin-flip net} (descriptive)."""
    out = {}
    side = _side(scores.get(EXIT_SIGNAL))
    trades = {name: day_trades.get(("atm", 60, side, name)) for name in EXIT_SETS} if side else {}
    if trades and all(t is not None for t in trades.values()):
        for name in ("E1", "E2", "E3"):
            out[name] = trades[name].ret_pct - trades["E0"].ret_pct
    for name in EXIT_SETS:
        call, put = (day_trades.get(("atm", 60, s, name)) for s in ("call", "put"))
        if call is not None and put is not None:
            out[f"coin {name}"] = (call.ret_pct + put.ret_pct) / 2
    return out


# --- scoring -----------------------------------------------------------------------------

def per_day(rows: dict) -> dict:
    """{(ticker, day): value} -> {day: mean over tickers}: one observation a day."""
    grouped = defaultdict(list)
    for (_, day), value in rows.items():
        grouped[day].append(value)
    return {day: statistics.fmean(v) for day, v in grouped.items()}


def summarize(daily: dict) -> dict:
    values = list(daily.values())
    years = {}
    for year in YEARS:
        rows = [v for d, v in daily.items() if d.year == year]
        years[year] = {"days": len(rows), "mean": statistics.fmean(rows) if rows else None}
    return {"days": len(values), "mean": statistics.fmean(values) if values else None,
            "t": session_lab._t(values), "years": years}


def _every_year_positive(summary: dict) -> bool:
    return all(y["mean"] is not None and y["mean"] > 0 for y in summary["years"].values())


def direction_verdict(excess: dict, net: dict) -> dict:
    """PASS = excess t >= FLOOR, excess positive every year, mean net > 0;
    INCONCLUSIVE = the t-stat or the every-year condition; FAIL = neither."""
    ex, nt = summarize(excess), summarize(net)
    strong, steady = ex["t"] >= FLOOR, _every_year_positive(ex)
    beats_costs = nt["mean"] is not None and nt["mean"] > 0
    verdict = ("PASS" if strong and steady and beats_costs
               else "INCONCLUSIVE" if strong or steady else "FAIL")
    return {"excess": ex, "net": nt, "verdict": verdict}


def exit_verdict(diff: dict) -> dict:
    """BETTER = t >= FLOOR and positive every year; WORSE = t <= -FLOOR."""
    s = summarize(diff)
    verdict = ("BETTER" if s["t"] >= FLOOR and _every_year_positive(s)
               else "WORSE" if s["t"] <= -FLOOR else "NO DIFFERENCE SHOWN")
    return {"diff": s, "verdict": verdict}


def selling_verdict(net: dict, dollars: dict) -> dict:
    """PASS = net t >= FLOOR and positive every year; INCONCLUSIVE = one of
    them. Tails beside it: worst day, the mean of the worst 5% of days, and the
    deepest drawdown of the summed daily dollars at one lot."""
    s = summarize(net)
    strong, steady = s["t"] >= FLOOR, _every_year_positive(s)
    verdict = "PASS" if strong and steady else "INCONCLUSIVE" if strong or steady else "FAIL"
    ordered = sorted(net.values())
    worst5 = ordered[:max(1, len(ordered) // 20)] if ordered else []
    equity = peak = drawdown = 0.0
    for day in sorted(dollars):
        equity += dollars[day]
        peak = max(peak, equity)
        drawdown = min(drawdown, equity - peak)
    return {"net": s, "verdict": verdict,
            "worst_day": ordered[0] if ordered else None,
            "worst_5pct": statistics.fmean(worst5) if worst5 else None,
            "max_drawdown": drawdown,
            "dollars_per_day": statistics.fmean(dollars.values()) if dollars else None}


def coverage(usable_days: dict, complete_days: dict) -> dict:
    """The coverage check. usable_days / complete_days: {ticker: set of days}.
    Drops ticker-years that lost more than MAX_YEAR_LOSS of their complete
    sessions; `enough` is False when fewer than MIN_DAYS days keep a ticker."""
    kept, dropped, lost = {}, [], {}
    for ticker, complete in complete_days.items():
        ok = usable_days.get(ticker, set())
        kept[ticker] = set()
        for year in sorted({d.year for d in complete}):
            year_days = {d for d in complete if d.year == year}
            good = ok & year_days
            share = 1 - len(good) / len(year_days) if year_days else 1.0
            lost[(ticker, year)] = (len(year_days) - len(good), len(year_days))
            if share > MAX_YEAR_LOSS:
                dropped.append((ticker, year))
            else:
                kept[ticker] |= good
    days = set().union(*kept.values()) if kept else set()
    return {"kept": kept, "dropped": dropped, "lost": lost, "days": len(days),
            "enough": len(days) >= MIN_DAYS}
