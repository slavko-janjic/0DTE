# All-day trend bot on SPY and QQQ shares (pre-registered)

Written and committed 2026-12-22, **before any of this was computed**. Nothing
here changes after the result is seen.

## Why

The 10:30 option bot's losing trades show no fixable mistake, and every extra 0DTE
trade pays about 3.4% of premium again. The owner asked for a bot that responds to
the market and trades more than once a day. Shares cost a few hundredths of a
percent a round trip and don't decay, so there the question can be asked at all.

The rule is the "noise area" of Zarattini, Aziz and Barbon, "Beat the Market"
(SSRN 4824172, first version 2024-05-10, SPY 2007-05..2024-04). Reported: 6.2% a
year, Sharpe 0.61 unleveraged; 19.6% with up to 4x leverage. The authors sell
trading products and nobody independent has confirmed it.

**Seen before writing this:** all of SIGNAL_RESEARCH.md. On shares, the morning
signals beat a coin by 1-2 bp a trade with option-style exits; held to 15:30 they
mostly fail. **Not seen:** any result of this rule on our data.

## The rule

SPY and QQQ, regular hours, complete sessions, the adjusted 1-minute bars, each
ticker on its own, one unit long, short or flat, no leverage.

- **Normal move** at minute m: mean over the previous 14 complete sessions of
  |price at m / that day's open - 1|.
- **Upper line** = max(today's open, previous close) x (1 + normal move);
  **lower line** = min(today's open, previous close) x (1 - normal move).
- **VWAP** from 09:30, typical price (H+L+C)/3 weighted by volume.
- **Checks** every 30 minutes from 10:00 to 15:30 (12 a day), using bars that
  ended before the check. The wanted position is
  - long if price > upper line and price > VWAP,
  - short if price < lower line and price < VWAP,
  - otherwise flat.
- A change fills at the open of the bar that starts at the check. Everything is
  closed at the last bar's close. No other stop or target.

This is stated as a pure "wanted position" rule, simpler than separate entry and
trailing-stop rules but the same idea: in while the move is beyond normal, out when
it falls back.

## Costs

Per side, as a share of the position: **1.25 bp** = IBKR's $1.00 fixed-plan minimum
on a $10,000 position (1.0) + half a spread and slippage (0.25). A flip pays two
sides. Also shown: 0 (gross), 0.6 (if a $0.35 minimum applies, unconfirmed), 2.25
($5,000 positions). Shorting is assumed available at no extra charge intraday.

## Verdict

One test: each day's net return averaged over SPY and QQQ, days without a trade
count as 0. Window: from the first day with 14 sessions behind it to 2026-12-04.
"After publication" = from 2024-05-10.

- **PASS**: net mean > 0 with t >= 2.0 over the whole window, net > 0 after
  publication, and net > 0 at 2.25 bp a side.
- **PROMISING**: net > 0 over the whole window and after publication, but not a PASS.
- **NO**: anything else.

Descriptive, no verdict: by period and ticker, long and short sides, trades a day,
win rate, average win and loss, worst day, deepest drawdown, buying at the open and
selling at the close, buy and hold, and checking every 5 minutes instead of 30.

## What follows

- PASS or PROMISING: a proposal for one new paper bot on shares, built only after
  the owner agrees, since the lab trades options today.
- NO: no bot, and this rule is closed, shares or options. Its parameters (14 days,
  30 minutes, band width) are not tuned afterwards.
- No real money and no change to the autopilot in any case.
