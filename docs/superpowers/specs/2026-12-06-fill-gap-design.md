# The lab's fill gap: measurement and correction (pre-registration)

Date: 2026-12-06. The measurements, candidate corrections, fit/test split and pass
rules below are frozen when this file is committed, before any lab quote has been
matched against a real option price. Nothing is added after results are seen;
anything looked at afterwards is labelled exploratory.

## Why

PR #52 (real-price replay) found the lab's paper fills run about 6-7 points of
premium per trade worse than real trades: across 232 closed `shadow_positions`
since 2026-10-20, entries a median 4.2% above the real Alpaca minute VWAP for the
same contract and minute, exits about 2.3 points of entry premium below it. SPY's
ATM spread is $0.01 and QQQ's $0.01-0.02, so the spread explains well under one
point of that.

Suspected cause: `data.market_data.correct_quote_delay` (PR #27) moves Yahoo's
15-minute-old quote to the current share price by inverting the old mid's implied
volatility (IV) at the old share price and repricing with that same IV. If IV
drifts in those 15 minutes (it falls after the open), the repriced quote carries
the old, richer IV.

This matters because the autopilot promotion rule needs the candidate's net P&L to
be positive: a lab that is several points too pessimistic can never promote.

## Data

| Part | Source |
|---|---|
| Lab quotes | `quote_snapshots`: the RAW Yahoo ATM call bid/ask (before the delay correction, `contract_quote(raw=True)`) and the live share price, about once a minute, 2026-07-31 to 2026-12-04. |
| Share price 15 minutes earlier | the same table's `spot` 15 minutes before (nearest row within ±2 minutes; else the row is skipped). This mirrors `get_spot_minutes_ago`. |
| Lab fills | closed `shadow_positions` with entry on or after 2026-10-20, SPY/QQQ, expiring the same day. |
| Real prices | Alpaca `v1beta1/options/bars` 1-minute VWAP (the free key), for each contract and minute above. Fetched into its own cache folder under the data directory (not the replay's cache, not AppData). |

Matching: a lab quote logged at wall-clock time t (in minute m after 09:30) is
compared with the real bar starting at minute m. A row with no real bar in that
minute is skipped and counted. Rows before 09:45 are skipped (the quote then still
reflects the pre-market, and the lab doesn't trade before 10:00). 0DTE only: the
contract expires that day.

**Gap** = lab price / real VWAP − 1, in percent of premium. The lab price of a
quote row is its mid after the correction being tested. For shadow fills, the lab
price is the stored `entry_price` / `exit_price`.

**Trade gap** (shadow positions) = lab trade return − real trade return, in points
of entry premium, where the real return uses the real VWAP at the entry and exit
minutes (no spread, no fees on either side, so only prices differ).

## Part 1 — diagnosis (descriptive, no pass/fail)

1. The delay itself: the median |gap| of the RAW Yahoo mid against the real VWAP
   at minute m − 15 versus at minute m.
2. The current correction (C0) on the quote rows: median gap by 15-minute bucket
   of minute of day, 09:45 to 16:00.
3. Shadow fills: median entry gap, exit gap and trade gap, split by side
   (call/put), by entry time bucket (10:00-10:14, 10:15-10:44, 10:45-11:59,
   12:00 and later) and by exit time bucket.
4. The IV drift: the median change in log IV over 15 minutes, by bucket, computed
   from the raw Yahoo series alone (the IV the quote at t implies at the share
   price of t − 15).

Expected if the suspicion is right: C0's gap is clearly positive at the open and
shrinks towards zero later in the day, and the IV drift has the opposite sign of
the gap in the same buckets.

## Part 2 — candidate corrections (fixed list)

- **C0** — the current correction (same IV, repriced at the current share price
  and time).
- **C1 — IV drift by time of day.** As C0, but the IV used to reprice is the
  inverted IV times exp(g(b)), where g(b) is the median 15-minute change in log IV
  for the time bucket b of the current minute (15-minute buckets from 09:45),
  estimated from the raw Yahoo quote series alone (Part 1, item 4). Needs no new
  data source live: the worker can refit it from its own quote log.
- **C2 — empirical price ratio.** As C0, then divide by exp(r(b)), where r(b) is
  the median log(C0 mid / real VWAP) in bucket b over the fit days. Needs the real
  bars to fit; a benchmark for how much a per-bucket correction can remove.

Alpaca's live quotes as a replacement for Yahoo can't be validated from history
(the free plan has no historical quotes and live freshness can't be checked on a
weekend); it is discussed, not tested.

## Fit and test split

Chronological. **Fit:** quote rows from 2026-07-31 to 2026-10-19. **Test:** quote
rows and shadow positions from 2026-10-20 to 2026-12-04 (the period the lab's
current numbers come from). g(b) and r(b) are computed on the fit rows only. If a
bucket has fewer than 100 fit rows, its g/r is 0.

## Pass rule (C1 is the proposed fix; C2 is a benchmark only)

C1 passes when, on the test period, all three hold:

1. On the quote rows from 09:45 to 11:59, the absolute median gap of C1 is at most
   half that of C0, and at most 1.0 point.
2. On the shadow positions, the absolute median trade gap of C1 is at most half
   that of C0. (C1 is applied to shadow fills by rescaling: lab price × C1 mid /
   C0 mid for the same ticker, minute and day, from the quote rows; a fill with no
   quote row within ±2 minutes is skipped and counted.)
3. No 15-minute bucket from 12:00 to 16:00 gets worse: C1's absolute median gap in
   each such bucket is no more than 0.5 points above C0's.

If C1 fails, the write-up says so and recommends nothing live. Whatever the result,
nothing in the worker changes without the user's go-ahead: a fix ships behind a
setting that defaults to the current behaviour.

## Addendum A (committed after Parts 1-2 were run, before Part 3 was run)

Parts 1-2 result, recorded here before going further: C1 passed rule 1 and failed
rules 2 and 3, so it is not proposed as the fix. Exploratory checks after that run
(fit days, and the full sample where marked) showed: the repriced quote's error has
deciles of about -8% / +13% around its median and persists for minutes
(autocorrelation 0.67 at 1 minute, 0.49 at 10); repricing the REAL 15-minute-old
price with exact share prices leaves almost as much (deciles -8.6% / +8.5%, all
days); and stop-loss exits sit 6.2 points below the real price while profit-target
exits sit 5.9 points above it. Hypothesis M: the trade gap comes from this noise
meeting threshold exits, not from the level bias (which hits entry and exit alike
and cancels in a trade's return).

### Part 3 — simulation (frozen here)

- **Positions:** the test-period shadow positions of Part 2 whose strategy has an
  exit config in the current `config/settings.yaml`. Real path P(m) = the real VWAP
  of the contract at minute m, forward-filled over missing minutes; skipped if
  there is no real bar at the entry minute.
- **Exit engine:** `paper_trading.engine.evaluate_exit` with the strategy's exit
  config, minutes_to_close = 390 − m, no composite score (no signal reversal), no
  catalyst rule, the high-water mark updated each minute. If nothing fires by
  minute 389, the exit is at P(389).
- **Price paths fed to the engine:** truth T = P(m); N0 = P(m)·exp(e0(m)); N1 =
  P(m)·exp(e1(m)). e0 = the C0 log gap, log(C0 mid / real VWAP), minute by minute
  from one randomly drawn FIT ticker-day of the same ticker. e1 = the lagged raw
  quote's log gap, log(raw Yahoo mid logged at wall minute m + 15 / real VWAP at
  m), drawn the same way: what the lab would see if it ran its option side 15
  minutes behind on the raw quotes (candidate **C3**). Missing minutes are
  forward-filled; a drawn day missing more than 20% of the needed minutes is
  redrawn. 50 draws per position, fixed seed.
- **Metrics (means over positions and draws):** G_same = the noisy path's return
  minus the real return at the same entry and exit minutes (the analogue of the
  observed trade gap); G_rule = the noisy path's return minus the truth path's
  return under the same rules (the bias a real-time trader would not have).
- **M passes** when the mean G_same under N0 is negative and within 3 points of
  the observed mean trade gap of Part 2.
- **C3 passes** when |mean G_rule under N1| is at most half of |mean G_rule under
  N0| and at most 1.5 points.

A pass for C3 is a design recommendation only: running the lab 15 minutes behind
is a worker change that needs the user's go-ahead.
