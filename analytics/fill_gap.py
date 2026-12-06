"""The lab's fill gap: its paper option prices against real trades.

Spec and results: docs/superpowers/specs/2026-12-06-fill-gap-design.md.

Two views, both matched minute by minute to Alpaca's real 1-minute VWAP for the
same 0DTE contract:

* quote rows - the worker's quote log (`quote_snapshots`): the RAW Yahoo ATM
  call quote and the live share price about once a minute. The lab's delay
  correction is replayed on them exactly (market_data.delay_shift), so the
  level of its error can be read by time of day, and the raw quote can be
  checked against the real price 15 minutes earlier (the delay itself).
* fills - closed `shadow_positions`: the stored entry/exit prices against the
  real price in the same minutes, and the trade's return against the real
  return over the same minutes.
* held quotes - the opt-in log of every HELD shadow contract
  (`held_quote_snapshots`, settings.yaml log_held_quotes): the raw Yahoo mid
  read at the market time it reflects (t - 15) against the lab's corrected mid
  read at t, each against the real price of its minute. This is the check the
  lagged lab (candidate C3) needs before it is built: addendum B of the spec.

Pure functions; research.py does the I/O.
"""
import bisect
import math
import random
import statistics
from collections import defaultdict
from dataclasses import dataclass
from datetime import date, datetime
from zoneinfo import ZoneInfo

from data.market_data import delay_shift

ET = ZoneInfo("America/New_York")
DELAY = 15                      # Yahoo's option quotes trail by 15 minutes
CLOSE = 390                     # minutes from 09:30 to 16:00
FIRST_MINUTE = 15               # before 09:45 the quote still reflects the pre-market
SPOT_TOLERANCE = 2.0            # minutes either side of t - 15 for the old share price
YEAR_MINUTES = 365.0 * 24 * 60  # market_data._years_to_expiration counts calendar time

ENTRY_BUCKETS = ((30, 45, "10:00-10:14"), (45, 75, "10:15-10:44"),
                 (75, 150, "10:45-11:59"), (150, CLOSE, "12:00 on"))
EXIT_BUCKETS = ((0, 75, "before 10:45"), (75, 150, "10:45-11:59"),
                (150, 330, "12:00-14:59"), (330, CLOSE, "15:00 on"))


@dataclass
class QuoteRow:
    ticker: str
    day: date
    minute: float               # minutes after 09:30, with seconds
    strike: float
    spot: float
    mid: float                  # raw Yahoo mid
    spot_then: float | None = None


@dataclass
class Fill:
    strategy: str
    ticker: str
    day: date
    side: str
    strike: float
    entry_minute: float
    exit_minute: float
    entry_price: float
    exit_price: float
    exit_reason: str


@dataclass
class HeldQuote:
    ticker: str
    day: date
    minute: float               # wall-clock minutes after 09:30 when the worker read it
    side: str
    strike: float
    spot: float | None
    raw_mid: float              # raw Yahoo mid: reflects the market at minute - DELAY
    lab_mid: float | None       # the mid the lab priced with (delay-corrected when it ran)


def minute_of(ts: str) -> tuple[date, float]:
    """(market date, minutes after 09:30) of an ISO timestamp."""
    local = datetime.fromisoformat(ts).astimezone(ET)
    return local.date(), local.hour * 60 + local.minute + local.second / 60 - 570


def bucket(minute: float) -> int | None:
    """15-minute bucket from 09:45 (0 = 09:45-09:59); None before 09:45."""
    return None if minute < FIRST_MINUTE else int((minute - FIRST_MINUTE) // 15)


def bucket_label(b: int) -> str:
    m = 570 + FIRST_MINUTE + 15 * b
    return f"{m // 60:02d}:{m % 60:02d}"


def attach_spot_then(rows: list[QuoteRow], delay: int = DELAY,
                     tolerance: float = SPOT_TOLERANCE) -> list[QuoteRow]:
    """Sets each row's spot_then: the share price logged nearest to `delay`
    minutes earlier on the same ticker-day, if one is within `tolerance`."""
    by_day = defaultdict(list)
    for row in rows:
        by_day[(row.ticker, row.day)].append(row)
    for day_rows in by_day.values():
        day_rows.sort(key=lambda r: r.minute)
        times = [r.minute for r in day_rows]
        for row in day_rows:
            target = row.minute - delay
            i = bisect.bisect_left(times, target)
            near = [j for j in (i - 1, i) if 0 <= j < len(times)
                    and abs(times[j] - target) <= tolerance]
            if near:
                j = min(near, key=lambda j: abs(times[j] - target))
                row.spot_then = day_rows[j].spot
    return rows


def lab_mid(row: QuoteRow, delay: int = DELAY) -> float | None:
    """The mid the lab's delay correction makes of this raw quote (C0): the
    same math as market_data.correct_quote_delay, timed by the row's minute."""
    if row.spot_then is None or row.spot_then <= 0:
        return None
    years_now = max(CLOSE - row.minute, 1.0) / YEAR_MINUTES
    years_then = years_now + delay / YEAR_MINUTES
    price = row.mid + delay_shift(row.mid, row.spot_then, row.spot, row.strike,
                                  years_then, years_now, "call")
    return price if price > 0 else None


def contracts_needed(rows: list[QuoteRow], fills: list[Fill],
                     held: list[HeldQuote] = ()) -> dict:
    """{(ticker, day): {(side, strike)}}: every contract to fetch real bars for."""
    needs = defaultdict(set)
    for row in rows:
        needs[(row.ticker, row.day)].add(("call", row.strike))
    for fill in fills:
        needs[(fill.ticker, fill.day)].add((fill.side, fill.strike))
    for quote in held:
        needs[(quote.ticker, quote.day)].add((quote.side, quote.strike))
    return dict(needs)


def _real(bars: dict, ticker: str, day: date, side: str, strike: float, minute: int):
    return bars.get((ticker, day), {}).get((side, strike), {}).get(minute)


def gap_pct(lab: float, real: float) -> float:
    return (lab / real - 1.0) * 100.0


def quote_gaps(rows: list[QuoteRow], bars: dict) -> list[dict]:
    """Per quote row with a real bar in its minute: the bucket, and the gap
    (% of the real VWAP) of the lab's corrected mid (c0), of the raw mid
    (raw_now), and of the raw mid against the real price `DELAY` minutes
    earlier (raw_lag, None without that bar)."""
    out = []
    for row in rows:
        b = bucket(row.minute)
        if b is None or row.minute >= CLOSE:
            continue
        minute = int(row.minute)
        real = _real(bars, row.ticker, row.day, "call", row.strike, minute)
        c0 = lab_mid(row)
        if not real or c0 is None:
            continue
        earlier = _real(bars, row.ticker, row.day, "call", row.strike, minute - DELAY)
        out.append({"ticker": row.ticker, "day": row.day, "bucket": b,
                    "c0": gap_pct(c0, real), "raw_now": gap_pct(row.mid, real),
                    "raw_lag": gap_pct(row.mid, earlier) if earlier else None})
    return out


def fill_gaps(fills: list[Fill], bars: dict) -> tuple[list[dict], int]:
    """Per fill with real bars at both its entry and exit minute: entry gap
    (% of the real entry), exit gap (% of the real exit), and trade gap (lab
    return minus real return over the same minutes, points of entry premium).
    Also returns how many fills had no real bar to match."""
    out, missing = [], 0
    for f in fills:
        real_in = _real(bars, f.ticker, f.day, f.side, f.strike, int(f.entry_minute))
        real_out = _real(bars, f.ticker, f.day, f.side, f.strike, int(f.exit_minute))
        if not real_in or not real_out or f.entry_price <= 0:
            missing += 1
            continue
        lab_ret = f.exit_price / f.entry_price - 1.0
        real_ret = real_out / real_in - 1.0
        out.append({"day": f.day, "ticker": f.ticker, "side": f.side, "strategy": f.strategy,
                    "reason": f.exit_reason, "entry_minute": f.entry_minute,
                    "exit_minute": f.exit_minute,
                    "entry": gap_pct(f.entry_price, real_in), "exit": gap_pct(f.exit_price, real_out),
                    "trade": (lab_ret - real_ret) * 100.0, "real_return": real_ret * 100.0})
    return out, missing


ATM_DOLLARS = 0.5               # |spot - strike| under this is at the money (QQQ/SPY: $1 strikes)
HELD_TIME_BUCKETS = ((FIRST_MINUTE, 150, "09:45-11:59"), (150, 330, "12:00-14:59"),
                     (330, CLOSE, "15:00 on"))


def moneyness(side: str, strike: float, spot: float | None) -> str | None:
    """'ATM', 'ITM' or 'OTM' at the live share price; None without one."""
    if spot is None:
        return None
    if abs(spot - strike) < ATM_DOLLARS:
        return "ATM"
    in_the_money = spot > strike if side == "call" else spot < strike
    return "ITM" if in_the_money else "OTM"


def held_gaps(quotes: list[HeldQuote], bars: dict, delay: int = DELAY) -> list[dict]:
    """Per held-contract quote with a real bar both in its own minute t and at
    t - delay, from 09:45 on: the gap (% of real VWAP) of the raw mid against
    the real price at t - delay, the market time it reflects (raw_lag: what a
    lab running 15 minutes behind would see), of the lab's corrected mid
    against the real price at t (lab: what the lab sees now; None without a
    corrected mid), and of the raw mid at t (raw_now). Same rows for all three,
    so the comparison is like for like."""
    out = []
    for q in quotes:
        b = bucket(q.minute)
        if b is None or q.minute >= CLOSE:
            continue
        minute = int(q.minute)
        real_now = _real(bars, q.ticker, q.day, q.side, q.strike, minute)
        real_then = _real(bars, q.ticker, q.day, q.side, q.strike, minute - delay)
        if not real_now or not real_then:
            continue
        out.append({"ticker": q.ticker, "day": q.day, "minute": q.minute, "bucket": b,
                    "side": q.side, "moneyness": moneyness(q.side, q.strike, q.spot),
                    "raw_lag": gap_pct(q.raw_mid, real_then),
                    "lab": gap_pct(q.lab_mid, real_now) if q.lab_mid else None,
                    "raw_now": gap_pct(q.raw_mid, real_now)})
    return out


# Addendum B of the spec, frozen before any held quote was logged.
C3_MIN_DAYS = 15
C3_MIN_ROWS = 1000
C3_MAX_MEDIAN_ABS = 3.5         # % - all held contracts (ATM calls run 2.3%)
C3_MAX_MEDIAN_ABS_GROUP = 5.0   # % - puts, and ITM contracts, each
C3_MAX_WIDTH_RATIO = 0.5        # raw_lag's p10..p90 width over the lab's, same rows


def _percentile(values: list[float], q: float) -> float:
    """Linear-interpolated percentile (q in 0..1); nan for no values."""
    values = sorted(values)
    if not values:
        return math.nan
    pos = q * (len(values) - 1)
    low = int(pos)
    high = min(low + 1, len(values) - 1)
    return values[low] + (values[high] - values[low]) * (pos - low)


def _width(values: list[float]) -> float:
    return _percentile(values, 0.9) - _percentile(values, 0.1)


def c3_verdict(hg: list[dict]) -> tuple[str, list[str]]:
    """('PASS' | 'FAIL' | 'TOO FEW', reasons) under addendum B's rules: on the
    rows where both are known, raw_lag is close to the real price (median |gap|)
    and its spread (p10..p90) is at most half the lab's."""
    rows = [r for r in hg if r["lab"] is not None]
    days = {r["day"] for r in rows}
    if len(days) < C3_MIN_DAYS or len(rows) < C3_MIN_ROWS:
        return "TOO FEW", [f"{len(rows)} rows on {len(days)} days; the rule needs "
                           f"{C3_MIN_ROWS} rows on {C3_MIN_DAYS} days"]
    reasons, ok = [], True

    def check(label, value, limit):
        nonlocal ok
        passed = not math.isnan(value) and value <= limit
        ok = ok and passed
        reasons.append(f"{label}: {value:.2f} (limit {limit:.2f}) {'pass' if passed else 'FAIL'}")

    check("median |raw@t-15 gap| %, all", _median(abs(r["raw_lag"]) for r in rows),
          C3_MAX_MEDIAN_ABS)
    for label, subset in (("puts", [r for r in rows if r["side"] == "put"]),
                          ("ITM", [r for r in rows if r["moneyness"] == "ITM"])):
        if subset:
            check(f"median |raw@t-15 gap| %, {label}", _median(abs(r["raw_lag"]) for r in subset),
                  C3_MAX_MEDIAN_ABS_GROUP)
        else:
            reasons.append(f"median |raw@t-15 gap| %, {label}: no rows (not tested)")
    lab_width = _width([r["lab"] for r in rows])
    ratio = _width([r["raw_lag"] for r in rows]) / lab_width if lab_width > 0 else math.nan
    check("p10..p90 width, raw@t-15 / lab", ratio, C3_MAX_WIDTH_RATIO)
    return ("PASS" if ok else "FAIL"), reasons


def held_report_lines(hg: list[dict]) -> list[str]:
    """The held-contract table (raw quote read 15 minutes back vs the lab's
    corrected quote now) and addendum B's verdict."""
    lines = ["", "## Held contracts: raw quote at t-15 vs the lab's corrected quote at t", ""]
    if not hg:
        return lines + ["No held-contract quotes matched to real bars (held_quote_snapshots is "
                        "empty until settings.yaml log_held_quotes is turned on)."]
    lines += [f"{len(hg)} quotes of held contracts on {len({r['day'] for r in hg})} days. Gap % "
              f"of the real VWAP: raw@t-15 = the raw Yahoo mid against the real price "
              f"{DELAY} minutes earlier (a lab run {DELAY} minutes behind); lab = the corrected "
              f"mid against the real price in its own minute (the lab today).", "",
              "| group | n | raw@t-15 median | raw@t-15 abs | raw@t-15 p10..p90 "
              "| lab median | lab abs | lab p10..p90 |",
              "|---|---|---|---|---|---|---|---|"]

    def row(label, rs):
        if not rs:
            return
        lag = [r["raw_lag"] for r in rs]
        lab = [r["lab"] for r in rs if r["lab"] is not None]
        lines.append(f"| {label} | {len(rs)} | {_fmt(_median(lag))} | "
                     f"{_fmt(_median(abs(v) for v in lag))} | "
                     f"{_fmt(_percentile(lag, 0.1))}..{_fmt(_percentile(lag, 0.9))} | "
                     f"{_fmt(_median(lab))} | {_fmt(_median(abs(v) for v in lab))} | "
                     f"{_fmt(_percentile(lab, 0.1))}..{_fmt(_percentile(lab, 0.9))} |")

    row("all", hg)
    for side in ("call", "put"):
        row(side, [r for r in hg if r["side"] == side])
    for m in ("ATM", "ITM", "OTM"):
        row(m, [r for r in hg if r["moneyness"] == m])
    for lo, hi, label in HELD_TIME_BUCKETS:
        row(label, [r for r in hg if lo <= r["minute"] < hi])
    verdict, reasons = c3_verdict(hg)
    lines += ["", f"C3 validation (spec addendum B): **{verdict}**", ""]
    lines += [f"- {reason}" for reason in reasons]
    return lines


def day_bootstrap_ci(values_by_day: dict, draws: int = 2000, level: float = 0.90,
                     seed: int = 20261206) -> tuple[float, float]:
    """Confidence interval for the mean of all values, resampling whole days
    (trades on one day share one quote error, so they aren't independent)."""
    days = [d for d, v in values_by_day.items() if v]
    rng = random.Random(seed)
    means = []
    for _ in range(draws):
        picked = [x for d in (rng.choice(days) for _ in days) for x in values_by_day[d]]
        means.append(statistics.fmean(picked))
    means.sort()
    tail = (1.0 - level) / 2.0
    return means[int(tail * (draws - 1))], means[int((1.0 - tail) * (draws - 1))]


def _median(values) -> float:
    values = [v for v in values if v is not None]
    return statistics.median(values) if values else math.nan


def _fmt(value: float) -> str:
    return "    -" if math.isnan(value) else f"{value:+5.1f}"


def report_lines(qg: list[dict], fg: list[dict], missing: int) -> list[str]:
    """The tables: the delay check, the lab's quote error by time of day, and
    the fills split by side, entry time, exit time and exit reason."""
    lines = ["## The lab's fill gap (lab price vs the real 1-minute VWAP)", ""]
    lag = [abs(r["raw_lag"]) for r in qg if r["raw_lag"] is not None]
    now = [abs(r["raw_now"]) for r in qg if r["raw_lag"] is not None]
    if lag:
        lines += [f"Delay check: the raw Yahoo mid is a median {_median(lag):.1f}% from the real "
                  f"price {DELAY} minutes earlier and {_median(now):.1f}% from the real price "
                  f"in its own minute ({len(lag)} quotes).", ""]
    lines += ["Quote rows (ATM call), median gap % of the lab's corrected mid:", "",
              "| bucket | n | SPY | QQQ | both |", "|---|---|---|---|---|"]
    by_bucket = defaultdict(list)
    for r in qg:
        by_bucket[r["bucket"]].append(r)
    for b in sorted(by_bucket):
        rs = by_bucket[b]
        cells = [_fmt(_median(r["c0"] for r in rs if r["ticker"] == t)) for t in ("SPY", "QQQ")]
        lines.append(f"| {bucket_label(b)} | {len(rs)} | {cells[0]} | {cells[1]} | "
                     f"{_fmt(_median(r['c0'] for r in rs))} |")
    if not fg:
        return lines + ["", f"No closed lab fills to match ({missing} without real bars)."]
    by_day = defaultdict(list)
    for r in fg:
        by_day[r["day"]].append(r["trade"])
    low, high = day_bootstrap_ci(by_day) if len(by_day) > 1 else (math.nan, math.nan)
    lines += ["", f"Lab fills: {len(fg)} matched on {len(by_day)} days ({missing} without real "
              f"bars). Mean trade gap {statistics.fmean(r['trade'] for r in fg):+.2f} points "
              f"(90% CI over days {low:+.2f} .. {high:+.2f}); "
              f"{sum(1 for v in by_day.values() if statistics.fmean(v) < 0)}/{len(by_day)} "
              f"days negative.", "",
              "| group | n | entry gap % | exit gap % | trade gap (median) | trade gap (mean) |",
              "|---|---|---|---|---|---|"]

    def row(label, rs):
        if rs:
            lines.append(f"| {label} | {len(rs)} | {_fmt(_median(r['entry'] for r in rs))} | "
                         f"{_fmt(_median(r['exit'] for r in rs))} | "
                         f"{_fmt(_median(r['trade'] for r in rs))} | "
                         f"{_fmt(statistics.fmean(r['trade'] for r in rs))} |")

    row("all", fg)
    for side in ("call", "put"):
        row(side, [r for r in fg if r["side"] == side])
    for lo, hi, label in ENTRY_BUCKETS:
        row(f"entry {label}", [r for r in fg if lo <= r["entry_minute"] < hi])
    for lo, hi, label in EXIT_BUCKETS:
        row(f"exit {label}", [r for r in fg if lo <= r["exit_minute"] < hi])
    reasons = defaultdict(list)
    for r in fg:
        reasons[r["reason"]].append(r)
    for reason, rs in sorted(reasons.items(), key=lambda kv: -len(kv[1])):
        row(f"exit: {reason}", rs)
    for lo, hi in ((-100, -30), (-30, -10), (-10, 10), (10, 40), (40, math.inf)):
        row(f"real return {lo}..{hi}%", [r for r in fg if lo <= r["real_return"] < hi])
    return lines
