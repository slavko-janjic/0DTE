# A 10:30 model that sees the wider market (pre-registered)

Written and committed 2026-12-22, **before the new data was downloaded or any
model fitted**. Nothing here changes after the exam result is seen.

## Why

Every direction rule tested so far reads only SPY's and QQQ's own prices. At 10:30
those beat a coin by 2-3% of premium a trade against 3.4% of costs and decay. The
owner asked how to make the bot pick better; the untested answer is information it
doesn't have: breadth, chips, bonds, the dollar, high-yield credit.

**Seen before writing this:** all results in SIGNAL_RESEARCH.md. trail30 and orb15
were picked because they worked over 2016-2026, which includes the exam years, so a
model using them starts with a flattering hand. **Not seen:** anything about the
new inputs, on any dates.

## Inputs (all known at 10:30, no later price)

`size(x) = clip(x / (2 x median |x| over the previous 20 complete sessions), -1, 1)`,
the scoring trail30 already uses. "Since open" is 09:30's open to the last price
before 10:30.

| # | Input | Definition |
|---|---|---|
| 1 | trail30 | the ticker's 10:00-10:30 move, as today |
| 2 | orb15 | the ticker's opening-range breakout at 10:30, as today |
| 3 | session_move | the ticker's move since open, as in the intraday study |
| 4 | breadth | sectors up minus sectors down since open, over 9 (XLB XLE XLF XLI XLK XLP XLU XLV XLY) |
| 5 | equal_weight | size(RSP since open minus SPY since open) |
| 6 | chips | size(SMH since open) |
| 7 | bonds | size(TLT since open) |
| 8 | dollar | size(UUP since open) |
| 9 | credit | size(HYG since open) |

A ticker-day missing any input is left out: not trained on, not traded. Source:
Alpaca 30-minute SIP bars (free plan), cached under `history/market30/`.

## Model

- One ridge regression for SPY and QQQ together, **no intercept**, so it can't learn
  "always buy calls".
- Target: a call's excess over the coin at 10:30, `(call - put) / 2` in % of premium,
  from the simulated option label (today's exits) for **2016-2023 only**. Each day
  has weight 1, split between its tickers.
- The penalty comes from {0.01, 0.1, 0.3, 1, 3, 10, 30} x total weight, by lowest
  leave-one-year-out squared error over those eight years.
- **Trade** the side of the prediction only when |prediction| >= **3.4**, the real
  cost of a 10:30 coin flip in % of premium. Otherwise stand aside.
- The fitted model is committed to the repo **before** the exam is run.

## The exam: once

Real option prices exactly as in the 2026-12-06 replay (window 2024-02 ..
2026-12-04, coverage, half-spreads, $2.10 fees, one observation per day). Floor:
t = sqrt(2 ln 18) = **2.40** (18th test on this data).

- **PASS**: at least 100 traded days, excess over the coin t >= 2.40, excess positive
  in each of 2024, 2025 and 2026, and mean net per trade > 0.
- **PROMISING**: not a PASS, but at least 100 traded days, net > 0, excess positive in
  each year, and its leave-one-year-out trades in 2016-2023 beat trail30's excess
  over the same years.
- **NO**: anything else, including too few confident days. If eight years of data
  can't produce 100 days on which the model expects to cover its costs, that is
  the answer.

Descriptive, no verdict: the model trading every day; the same model with inputs
1-3 only (what the wider market adds); weights; per ticker; net at 3h and h = 0.

## What follows

- PASS or PROMISING: one new paper agent, "Learned morning", same money, sizing and
  exits as "Morning 10:30", judged after 60 of its own trading days. The model
  isn't refitted meanwhile.
- NO: no agent, and predicting the 10:30 direction is closed. Next is cutting costs
  (Task 1 of the decision-quality plan).
- No real money and no change to the autopilot in any case.
