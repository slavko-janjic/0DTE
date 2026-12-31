# Trend day or choppy day, and two setups that depend on it (pre-registered)

Written and committed 2026-12-31, **before any result of this test was computed**.
Nothing below changes after the first result is seen.

## Why

A Reddit trader buys options on pullbacks to the 8 EMA on trending days and on
VWAP rejections on choppy days. The post gives no rule for telling the days
apart, no stop and no exit. Three questions: can the day type be estimated in
time, do the two setups make money on SPY/QQQ same-day options after costs, and
does the estimate make them better?

## Data

- Share bars 2016-01 .. 2026-12-09 (SPY, QQQ, 1 minute), premarket bars, daily
  VIX, FOMC/CPI/jobs dates: the research cache, copied; 2026 topped up.
- Option prices: the 1-minute trade VWAPs of `history/ema_short/options/`
  (2024-02-16 .. 2026-12-09, every $1 strike the day's at-the-money price
  passed). Strikes and setups come from raw (as-traded) share bars.
- Complete sessions only. NYSE half days are excluded by the volume rule: a
  session whose 13:15-15:59 volume is under 10% of its total is a half day.

## 1. The day type

For a window from moment s to 16:00: efficiency = |last close - price at s| /
(high - low). **Trend** = efficiency >= 0.6, otherwise **chop**. (A pure random
walk averages about 0.5.) Second outcome, **size**: the window's range (% of
price) is above its own median of the previous 20 sessions.

Estimates are made at three moments, each about the window that starts THEN, so
no part of the outcome is already known: 09:30, 10:00, 10:30.

Inputs at 09:30: |gap| to the 09:29 price over its 20-day median; premarket range
over its 20-day median; premarket |drift| / range; previous VIX close (log) and
that over its 20-day mean; a flag for FOMC, a flag for CPI or jobs; yesterday's
efficiency; yesterday's range over its 20-day median. At 10:00 and 10:30 add, for
the session so far: |move| and range over their 20-day medians, efficiency, how
one-sided price has been against VWAP (|2 x share above - 1|), volume over its
20-day median.

Model: ridge logistic regression (penalty 1 on standardized inputs, summed loss),
SPY and QQQ pooled, trained on all earlier years, scored on the next: 2018 to
2026. No tuning.

6 tests (3 moments x 2 outcomes). USEFUL = AUC above 0.5 with t >= 2.39 (5%
one-sided over 6 tests; standard error from 2,000 resamples of whole days), AUC
above 0.5 in each of 2018-20, 2021-23, 2024-26, and a lower Brier score than
always quoting the training years' average rate. Shown beside it: the trend rate
in the top and bottom third of estimates, and the rule "same as yesterday".

Descriptive: the app's own dealer-gamma regime at 10:00 (July 2026 on), trend
rate on negative against positive days.

## 2. The setups

Long setups below; shorts mirror them. Bars are aligned to 09:30. A decision when
a bar closes at moment b buys the at-the-money option ($1 strike nearest the
price) in minute b. Entries 10:00-15:00, everything out at 15:30, one position at
a time and at most 3 entries per ticker, setup and day.

- **EMA5 / EMA10**, 5- and 10-minute bars, 8-period EMA of closes running across
  sessions: the previous 3 bars of the session had lows above their EMA; this bar's low
  is at or below its EMA and it closes above; the close is above session VWAP and
  the session's open. Buy a call.
- **VWAP**, 5-minute bars: at least 70% of the session's earlier closes were above VWAP;
  the previous bar's low was above VWAP; this bar's low is at or below VWAP and it closes
  above. Buy a call.

Exits, both tested:
- **2R**: stop when a 1-minute close passes the touch bar's low (at least 0.05%
  from entry), target at twice that distance.
- **ride**: out when a bar of the setup closes on the wrong side of its line
  (EMA or VWAP).

Costs: half-spread per side SPY $0.005, QQQ $0.01; fees $2.10 a round trip, one
contract. Stress row at three times the spread. Missing option bars: first bar up
to 5 minutes later; an entry without one is skipped, an exit without one uses the
latest earlier bar.

**Coin flip**: the average of the call and the put, bought and sold in the same minutes
at the same strike. Excess = the trade minus that.

**The estimate as a filter**: the latest estimate at entry time (10:00 or
10:30), above the training years' median estimate = trend-likely, else
chop-likely. EMA setups trade only trend-likely, VWAP only chop-likely.

12 money tests (3 setups x 2 exits, unfiltered and filtered). One observation per
day: the mean return on premium over that day's trades. The lab has already run
33 rules, so:
- **PASS**: mean net > 0, excess t >= 3.06 (5% one-sided over 45 rules), excess
  positive in 2024, 2025 and 2026.
- **PROMISING**: mean net > 0 and excess t >= 2.23.
- **NO**: anything else.

The filter helps a setup if kept trades beat skipped trades with Welch t >= 2.39.

Descriptive only: the same trades in share price (basis points, before costs)
from 2016; the setups on days that really turned out trend or chop from 10:00 on
(perfect foresight, not tradable); trades a day; win rate.

## Not in scope

The 200 SMA idea, other lengths, stops or thresholds. Nothing live changes.

# Addition: the size of the move (also written before any result was computed)

Asked for by the owner on 2026-12-31 while the data was being prepared.

## 3. Can we predict the day's range better than option prices?

Outcome: log of the range (high - low, % of price) from the moment to 16:00.
Moments 09:35, 10:00, 10:30. Days with option prices only (2024-02-16 ..
2026-12-09).

- **Options**: log range = a + b x log(at-the-money straddle / price), the straddle
  being the call's plus the put's VWAP in that minute (first bar within 5). Fitted
  on earlier days only, refitted monthly, so a steady over- or underpricing is
  corrected and is not counted as a win for us.
- **Ours**: ridge regression (penalty 1) on the inputs of part 1 for that moment
  plus the window's own 20-day median range, trained on all earlier years since 2016.
  09:35 uses the 09:30 inputs.
- **Both**: log range on both forecasts, fitted like Options.

Scored from the 251st option day on. 6 tests (ours against options, both against
options, at 3 moments): BETTER = lower squared error with t >= 2.39 over days (SPY
and QQQ averaged per day) and lower in 2025 and in 2026.

Descriptive: buying the straddle and selling at 15:30, after costs, on the third of
scored days where Both exceeds Options most, against all scored days.

## 4. Does sizing by that forecast cut drawdowns?

Ours at the latest moment before entry (10:00 or 10:30), divided by the window's
20-day median range = r. **Wild = r >= 1.25.** On wild days: 0.7 of the usual size
and a stop at -50% instead of -35% (the same money at risk). Other days unchanged.

- **Main test**: the Morning 10:30 rule (trail30) replayed on real option prices,
  2024-02-16 .. 2026-12-09, today's exits, equal premium per trade. Deepest drawdown of
  the running total, at the SAME average size (otherwise trading smaller wins by itself).
  HELPS = drawdown smaller in at least 95% of 2,000 paired resamples of 5-day blocks,
  and the mean return per unit of premium not lower.
  Shown apart: size only, stop only.
- **The bots' own closed trades** (autopilot, Morning 10:30, and Morning that skips
  quiet premarkets): size only on the recorded results, same average size. Descriptive.
  Fewer than 30 wild-day trades = too few to conclude anything.
