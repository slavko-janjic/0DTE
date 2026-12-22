# Morning 10:30, strong moves only: real-price test (pre-registered)

Written and committed 2026-12-22, **before any result below was computed**.
Nothing here changes after the first result is seen.

## Why

`trail30@10:30` (agent "Morning 10:30") follows the 10:00-10:30 move every day,
however small that move was. On real option prices it beats a coin flip by +2.3%
of premium a trade (t 1.72) and still loses -1.1% after costs (SIGNAL_RESEARCH.md,
2026-12-06). Costs are paid per trade, so the open question is whether the edge
sits in the bigger moves, or in the mornings when SPY and QQQ agree.

**Seen before writing this:** trail30's all-days results, 2016-2026 simulated and
2024-2026 real; the live agent's 88 trades split by ticker, side, month and exit;
and one trade's strength (2026-12-22, 0.32, a loss). **Not seen:** any split of
any data set by the size of the move or by agreement.

## The rules

The score is the existing one: `trail30 = clip(move / (2 x median))`, where the
move is 10:00 to 10:30 and the median is the ticker's own absolute move over its
previous 20 complete sessions. So |score| = 0.5 is exactly a median-size move.

| Test | Trades trail30's side only when |
|---|---|
| V1 strong | \|score\| >= 0.5 for that ticker |
| V2 agree | SPY's and QQQ's scores are both known, non-zero and have the same sign |
| V3 both | V1 and V2 |

0.5 is chosen because it is "a normal move", not by trying values. No other
threshold is run. Entry 10:30, ATM strike, exits (E0), sizing: unchanged.

## Data and costs

The 2026-12-06 replay exactly as it stands: the same cached Alpaca option bars,
window (2024-02 .. 2026-12-04), coverage rules, half-spreads, stress rows (3h, 0)
and $2.10 fees (`analytics/option_replay.py`). One observation per day (mean over
the day's tickers). Nothing is fetched.

**Earlier-years check**, on data the replay doesn't touch: the same three rules on
the simulated option label for 2016-2023 (`intraday_lab`, 10:30). The simulator's
level can't be trusted, so only excess over the coin flip is read.

## Verdicts

Floor: t = sqrt(2 ln 17) = **2.38**, since 17 tests will have been run on real
option prices (12 + 2 + these 3).

- **PASS**: excess over the coin t >= 2.38, excess positive in each of 2024, 2025
  and 2026, and mean net per trade > 0.
- **PROMISING**: not a PASS, but all of: mean net per trade > 0; excess positive in
  each of the three years; and in the 2016-2023 check, excess above unfiltered
  trail30's over the same years.
- **NO**: anything else.

With roughly half the days left, the standard error is about 2% a trade, so an
excess under ~5% can't PASS here. That is why PROMISING exists: it buys a forward
test on paper, not a conclusion.

Descriptive, no verdict: net on kept vs skipped trades with a Welch t (one value
per day per group), win rate, trades kept, per ticker, net at 3h and at h = 0.

## What follows

- The best rule that is PASS or PROMISING (PASS first, then higher t) becomes
  **one** new paper agent beside "Morning 10:30", with the same money, sizing and
  exits. At most one.
- It is judged against "Morning 10:30" and the coin flip after **60 trading days**
  of its own, not before, and its rule isn't changed meanwhile.
- All NO: no agent, and "filter trail30 by its size or by agreement" is closed.
- No real money and no change to the autopilot in any case.
