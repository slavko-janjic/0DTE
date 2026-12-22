# Paper shares bot: the all-day trend rule, forward

Owner's go-ahead 2026-12-23, after the rule came out PROMISING
(`2026-12-22-all-day-shares-design.md`). Paper only; the autopilot, the lab and every
other agent are untouched.

**What it trades.** Exactly the tested rule, on SPY and QQQ: 12 checks a day from
10:00 to 15:30 ET, long / short / flat, everything closed at 16:00. $20,000 of paper
money, $10,000 a position in whole shares, both ways, no leverage. No parameter is
tuned and no guard is added that the test didn't have. Half days are sat out.

**Fills.** The latest price when the worker acts (within about a minute of the check),
0.25 bp worse than quoted, plus $1.00 an order. A flip is two orders, as in the test.
The close is the day's last regular price. A check more than 10 minutes late (PC off,
no data) is skipped and the position kept until the next one; an open position is
closed at that day's last price even if the worker only comes back later.

**Data.** Normal range and previous close: Alpaca 30-minute bars, the tested source.
Today: Yahoo 1-minute bars. On 2026-12-22 the two agreed within 0.3 bp on price and
7 bp on VWAP at every check.

**Where.** `paper_trading/shares.py` (decisions, no I/O), `storage/shares.py` (its own
tables: `share_trades`, and `share_checks` with what every check saw),
`shares_bot.py` (one step, called by the worker each cycle; an error in it is
logged and never stops the cycle). Shown in the Agents table on the Autopilot page.

*Considered:* reusing the options lab's table (needs a strike and an expiry, and
multiplies by 100) and a separate scheduled task (one more thing to restart after a
power cut). Neither is worth it.

**How it is judged.** After 60 trading days: do its trades match the tested rule run
over the same days, and are the fills as good as assumed? Sixty days can't show
whether it makes money (the expected net is about 1.6 bp a day against 45 of
noise), so a good or bad P&L by then decides nothing by itself.
