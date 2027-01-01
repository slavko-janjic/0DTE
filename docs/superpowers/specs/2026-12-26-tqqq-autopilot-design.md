# TQQQ autopilot: a copy of the autopilot on TQQQ same-day options

Owner's request 2026-12-26: a TQQQ-only copy with $5,000 of its own, on same-day
options, leaving the current autopilot as it is. Paper only.

**What it does.** Reads the autopilot's QQQ signal and decides with the autopilot's own
function and settings (gate, 10:00-11:00 window, catalyst stand-down, 5% a trade, daily
loss limit), then buys TQQQ's at-the-money call or put expiring today. Exits are the
autopilot's: +50%, -35%, trailing stop, out 30 minutes before the bell.

**Why QQQ's signal.** Same index, and TQQQ has no signal history to calibrate a gate on.
Polling TQQQ in full would also cost about five more Yahoo requests a minute all day; the
copy reads TQQQ's options only near the entry window and while it holds.

**Expiry days.** TQQQ lists Monday, Wednesday and Friday expiries (moved when one is a
holiday). On other days the nearest contract is not a same-day one, so it stands aside.

**Separate.** Its trades are rows of the lab table under `autopilot_tqqq`, its balance is
computed from them, and its switch is its own (`bot_switches`). It runs after the
autopilot in each cycle and its errors are only logged. Switched off, it opens nothing but
still manages what it holds.

**Alerts.** Its own ARMED and OPENED pushes, named "TQQQ autopilot". Push only: the
in-page sound stays with the autopilot.

**Known weakness: cost.** IBKR's recorded quotes, 30-90 minutes after the open, had a
median spread of 8.7% of the premium for TQQQ against 0.8% for QQQ (two days, Dec 23-24).
Options at about $0.30 also mean more contracts, so fees are about 4.7% of a $240 trade
against about 1% for the autopilot. Together roughly 12 points a trade more than on QQQ.
Each entry stores bid, ask and spread, so this can be measured.

*Considered:* TQQQ shares (cheaper, every day; the owner chose options), an AI agent (the
risk gate refuses options on leveraged ETFs, and still does), and adding TQQQ to
`autopilot.tickers` (it would share the autopilot's money and daily caps).
