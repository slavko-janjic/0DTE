# Selling 0DTE options on the 200 EMA: real-price replay (pre-registered)

Written and committed 2026-12-10, **before any option price for this test was
fetched**. Nothing below changes after the first result is seen.

## Why

The owner asked to try a strategy from a Reddit post: sell an at-the-money 0DTE
QQQ option on the side of the 1-minute 200 EMA, and flip when price closes on
the other side. The poster reports a few profitable weeks. A few weeks say
little about a naked short option (it wins small and often until it doesn't), so
we replay it on ~700 sessions of real option prices before anything else.

Prior evidence (SIGNAL_RESEARCH.md, "Real-price replay", 2026-12-06): selling
premium at 10:30 and holding (iron butterfly, iron condor, credit spread) lost
after fees. This strategy differs in a trend filter, a minute-level stop, and
one leg instead of four, so it gets its own test.

## The strategy, exactly

Per ticker and session, on **raw (as-traded)** 1-minute share bars, regular
hours only (`history/raw/`):

1. **EMA.** 200-period EMA of 1-minute closes, alpha = 2/201, run continuously
   over regular-hours bars: it starts on the earliest cached session and carries
   from each session's last bar to the next session's first. A session is used
   only if the previous session exists in the cache (so the EMA is warm at
   09:30).
2. **Side.** After bar m closes (m = 0 is 09:30-09:31): close > EMA means "above",
   close < EMA means "below", equal keeps the previous side. Above: be **short
   the ATM put**. Below: be **short the ATM call**.
3. **Strike.** ATM = the $1 strike nearest that bar's close
   (`option_replay.nearest_strike`), fixed for the life of that position.
4. **Trading.** The decision at bar m acts at minute m+1. First position after
   bar 0. A side change closes the open position and opens the other side at the
   then-ATM strike. No new position after bar 374 (decided at 15:44, so the last
   entry is 15:45); side changes after that only close.
5. **Flat at 15:50.** Anything open is bought back at minute 380.
6. **One contract** per position.

## Prices and costs

- Option prices: Alpaca 1-minute trade bars (VWAP) for the contract, from
  `data/option_history.fetch_day`. A fill at minute t uses the bar at t; if there
  is none, the first bar up to 5 minutes later. If none of those exists either:
  an entry is skipped (flat until the next side change), and a buy-back uses the
  most recent earlier bar of that contract. Every fallback is counted and
  reported.
- Spread: sell at VWAP minus h, buy back at VWAP plus h. h is the measured
  half-spread from `history/options/spreads.json` (created 2026-12-06), the
  larger of its values per ticker: **QQQ $0.01, SPY $0.005.** Stress rows at 3h
  and at h = 0.
- Fees: `paper_trading.costs.round_trip_fees(1, config costs)` per position
  ($2.10 with today's settings), charged whether or not the position made money.
- P&L per position = (sell price - buy price) x 100 - fees. Day P&L = sum.

## Window and data

- Sessions 2024-02-16 (Alpaca's first full option day) through **2026-12-09**,
  QQQ and SPY, complete raw sessions only (`Session.complete()`), with the
  previous session cached.
- Contracts fetched per ticker-day: calls and puts at every $1 strike from the
  nearest strike to the day's lowest close through 09:30-15:45, minus 1, up to
  the nearest strike to the highest close, plus 1. Cached apart from the earlier
  replay, under `history/ema_short/options/`.
- A ticker-day is **unusable** if more than 3 of its entries had to be skipped
  for lack of an option bar, or if it has no option bars at all. Coverage stop: if more than 20% of a
  ticker's sessions in a year are unusable, that ticker-year is dropped and
  reported; fewer than 400 usable days in all means no verdict.

## Tests and the pass rule

Two tests (QQQ, SPY). A test **PASSES** only if all hold:

1. Mean net P&L per day (1 contract) > 0 with **t >= 2.23** (the floor used for
   the 12-test replay, kept although only 2 tests are run here; stricter).
2. Mean net P&L per day > 0 in **each** of 2024, 2025 and 2026.
3. Still > 0 at 3h (the stress row). Otherwise it reads PASS (fragile).

Anything with t <= -2.23 is FAIL (reliably loses); otherwise INCONCLUSIVE when
the mean is positive, FAIL when it isn't.

Descriptive rows (no verdict): the **random-side control** (same side-change
times and strikes, side drawn by a coin, seed 20261210) to show whether any
result comes from the EMA side or from selling premium in itself; win rate of
days; positions per day (median, 90th percentile); worst day; worst 5% of days;
deepest drawdown of the daily-P&L sum; **return on margin**, using the standard
naked-short requirement for an ATM option: 20% of the share price x 100 plus the
premium received (about $13,000 for QQQ at $650); per-year rows.

## What follows

- Any PASS: add it as a pre-registered paper strategy in the shadow lab (one
  contract, the same rules, live quotes from the IB feed), judged on fresh
  months only. No real trades in any case.
- Nothing passes: written up in SIGNAL_RESEARCH.md as a closed question.

## Not in scope

Letting positions expire instead of closing at 15:50, other EMA lengths, other
start times, size scaling, defined-risk versions. Those would be new tests,
written down before they are run.
