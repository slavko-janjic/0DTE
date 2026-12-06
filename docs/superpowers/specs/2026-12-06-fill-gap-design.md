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

## Results (2026-12-06, after both pre-registrations were committed)

Reproduce with `python research.py fillgap` (defaults to the test period from
2026-10-20; real bars cached in `<data dir>/history/fill_gap/`). Fit period:
20,402 quote rows on 70 ticker-days. Test period: 23,213 quote rows on 66
ticker-days and 1,001 lab fills on 33 days, every one matched to a real bar.

### Part 1 — diagnosis

1. **The delay is exactly 15 minutes.** The raw Yahoo mid is a median 2.3-2.5%
   from the real price 15 minutes earlier and 22-25% from the real price in its
   own minute. Against lags of 11-19 minutes the error is lowest at 15 (2.3%;
   14 and 16 give 5.7% and 4.3%).
2. **The correction (C0) has a level bias that follows time of day** (test
   period, median gap of the corrected mid): +5.9% at 09:45, +4.2% at 10:00,
   +2.8% at 10:30, about +2% to 11:59, near 0 from 12:00 to 13:45, then
   negative: -1.9% at 14:00, -4.9% at 15:00, **-15.7% at 15:30 and -33.6% at
   15:45**. The fit period shows the same shape.
3. **The IV drift explains the level.** The median 15-minute change in log IV
   from the raw Yahoo series is -2% to -4% between 10:00 and 10:44, about -1.5%
   to 11:59, near 0 at midday, then +2% to +6% from 14:00 and +16% at 15:30. That
   is the opposite sign to the gap in each bucket, as expected. (Late in the day
   the calendar-time Black-Scholes model takes off too much time decay over 15
   minutes; real 0DTE prices decay more slowly into the close.)
4. **Lab fills:** entry +3.7% above the real price, exit -2.6% below it, and
   **mean trade gap -6.35 points of entry premium (90% CI over days -9.3 to
   -3.8; 28 of 33 days negative)**. Calls -7.2 (mean), puts -5.6; ITM worse than
   ATM. The gap does not shrink much with exit time; entries after 10:45 are too
   few (33) to say.

### Part 2 — C1 (IV drift by time of day) fails

| Rule | C0 | C1 | Verdict |
|---|---|---|---|
| 1. Quote rows 09:45-11:59, median gap | +2.89% | +0.97% | pass (≤ 1.0 and ≤ half) |
| 2. Lab fills, median trade gap | -6.53 | -5.99 | **fail** (needed ≤ 3.27) |
| 3. No bucket from 12:00 worse by > 0.5 | | 13:30: 0.42 → 1.06 | **fail** |

C1 fixes the level (12:00-16:00: -2.25% → -0.68%; C2, the benchmark fitted on
real bars, gets -0.10%) but barely moves the trade gap: entries and exits are
both too rich in the morning and the error cancels in a trade's return. C1 is
not recommended.

### Addendum A — the noise hypothesis also fails

Simulated with error paths from other days, the noise produces no trade gap
(N0: mean G_same +0.07, needed within 3 points of -6.35). **M fails.** C3 (the
lagged lab) also fails its rule by 0.01 point (G_rule 0.64 against a limit of
0.63). Since the simulated benchmark doesn't reproduce the real gap, that test
says little either way.

### What the gap is (exploratory, after both tests)

- **False stops.** Trades that really lost only 10-30% at the lab's exit minute
  (n = 251) carry a mean trade gap of -14.3: the lab paid +8.1% too much at
  entry and valued the exit -11.0% too low, so its -35% stop fired on a trade
  that hadn't reached it. Stop-loss exits overall: lab return -40%, real return
  over the same minutes -31.5%. Lab high-water marks run +29% over entry against
  +19% for real prices, so the lab's held prices swing more than real ones.
- **It isn't independent noise.** On the ATM call quote rows, the corrected price
  tracks the real 15-minute move one for one (slope 1.00, R² 0.90), and its error
  is uncorrelated with the move (slope -0.01). Error paths from other days don't
  reproduce the gap. So it comes from the held contracts themselves, whose raw
  quotes the worker doesn't log (they are puts, ITM strikes, or strikes that have
  drifted away from ATM). It can't be pinned down any further from stored data.
- **No repricing model can make a 15-minute-old quote accurate.** Repricing the
  REAL 15-minute-old price with exact share prices leaves errors of -8.6% / +8.5%
  (10th/90th percentiles). The lab's own correction is only a little worse
  (-10.9% / +11.2%). Raw quotes read at the time they reflect are within a median
  2.3%.

### Proposal (nothing live changes without the user's go-ahead)

1. **Promotion:** while the lab runs on corrected Yahoo quotes, its absolute P&L
   is about 6 points a trade too low (CI 4-9) for the morning stop/target
   strategies. Judge "net P&L positive" with the real-price replay (PR #52) rather
   than the lab's own P&L. Comparisons against the coin stay fair, because every
   strategy carries the same gap.
2. **Fixing the lab itself:** stop repricing. Run the lab's option side 15
   minutes behind, on the raw quotes at the market time they reflect (C3): fill an
   entry decided at t with the raw quote seen at t + 15, and evaluate exits in
   market time. Before building it, validate it: log the raw quote of every held
   shadow contract for a few weeks (a small worker change, in its own table), then
   rerun this comparison on those contracts. Alternatively, try Alpaca's free
   indicative option quotes live on a weekday. Sources disagree on whether they
   are real-time; Alpaca staff describe them as real-time OPRA "randomized a bit".
3. **Late-day valuations are badly low** (-16% at 15:30, -34% at 15:45). Anything
   that exits at the 15:30 time cutoff or is valued then is understated. Watch
   this for hold-to-cutoff strategies such as the Fed-day straddle.

## Addendum B — validating C3 on held contracts (frozen before any held quote was logged)

Committed 2026-12-06 with the logger itself, before a single held-contract quote
exists. The lagged lab (proposal 2) rests on one claim: a raw Yahoo quote, read
at the market time it reflects, is close to the real price for the contracts the
lab actually holds (puts, ITM strikes, strikes drifted from ATM), not just for the
ATM call the quote log covers (2.3% there, Part 1).

- **Data:** `held_quote_snapshots`, written by the worker when
  `settings.yaml log_held_quotes` is on (default off; the user turns it on). One
  row per distinct held contract per poll, market hours only: raw bid/ask, the
  delay-corrected bid/ask the lab priced with, the live share price, the share
  price 15 minutes earlier, and how many positions hold it. Nothing about fills or
  exits changes.
- **Rows used:** 0DTE contracts of SPY and QQQ, from 09:45 to 15:59, with a real
  Alpaca 1-minute bar both in the wall minute t of the poll and at t − 15, and
  with both a raw mid and a corrected mid. raw@t-15 = the gap
  (mid / VWAP − 1, %) of the raw mid against the real VWAP at t − 15; lab = the
  same for the corrected mid against the real VWAP at t.
- **Minimum sample:** 1,000 such rows on at least 15 trading days; until then the
  verdict is TOO FEW and nothing is concluded.
- **C3 is validated when all of these hold:**
  1. median |raw@t-15| over all rows ≤ 3.5% (1.5 × the ATM call's 2.3%);
  2. median |raw@t-15| ≤ 5.0% for puts, and separately for ITM contracts
     (|share − strike| ≥ $0.50 on the in-the-money side), wherever they have rows;
  3. the p10..p90 width of raw@t-15 is at most half the p10..p90 width of lab on
     the same rows (false stops come from the spread of the error, not its level).
- `python research.py fillgap` prints the table (all, call, put, ATM/ITM/OTM,
  09:45-11:59 / 12:00-14:59 / 15:00 on) and this verdict
  (`analytics.fill_gap.c3_verdict`).

A pass is a design recommendation only: building the lagged lab is a worker
change that needs the user's go-ahead. A fail means the raw quotes of held
contracts are themselves off, and the lab's gap can't be fixed from Yahoo data.
