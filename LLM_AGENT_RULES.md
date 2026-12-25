# How the LLM agents are judged

**Status: in force. Approved by the owner on 2026-12-01**, before any agent had a
paper fill, so no result could have shaped it. The numbers do not change after
results are seen; a change starts a new version of this file and a new clock for
every agent.

Covers the six agents in `llm_agents:` (momentum, gamma, contrarian,
fundamentals, event, yolo), and since 2026-12-24 a seventh, `forum` (see "The
forum"). The rule-based agents and the lab keep their own rules.

## The three stages

| Stage | `mode` | Money | Who decides |
|---|---|---|---|
| Practice | `dry_run` | none, nothing is filled | - |
| Paper | `live` | $5,000 of paper money each | the owner |
| Real money | not built | real | the owner, separately |

`live` in the settings means **paper fills**. No stage change is automatic.
Passing a gate only allows the owner to say yes.

## Gate 1: practice to paper

Practice week: 2026-12-02 to 2026-12-08 (restarted, see the log). It checks that an agent works, not
whether it makes money: with no fills there is no track record, the book stays
empty, and exits are never exercised. Each agent needs:

1. At least 90% of its scheduled wake-ups completed with status `ok`.
2. Every dry order follows its own persona (instrument, size, expiry, stop).
3. Every fact a dry order rests on checks out against its source. One invented
   number that mattered to the decision is a fail. (Open: fundamentals' GOOGL
   claims, Q3 revenue below consensus and negative free cash flow.)
4. Its daily token cap held.

An agent that places no order can still pass on 1 and 4. All agents that pass
start **on the same day**, earliest Wednesday 2026-12-09, and not before the
"Build first" list below is done. An agent that fails gets a fix and a fresh
five-day practice week.

## What is measured

The unit is a **closed trade** (a straddle is one trade). Profit is net of
spread, fees and slippage, as a percentage of the agent's equity at entry. From
each trade its own control is subtracted; the difference is the **excess**.

| Agent | Control for each trade | What the excess shows |
|---|---|---|
| gamma | The average of the call and the put at the same strike, bought and sold at the same times | Whether it picks the side better than a coin. This is the fair form of `agent_coin`: same cost, same hold, no luck in the flip |
| momentum, fundamentals, yolo, forum | SPY with the same dollar exposure over the same time | Whether it picks better than the market |
| contrarian | Short SPY with the same dollar exposure over the same time | Whether the name falls more than the market, after the option's cost |
| event | Zero | Whether the straddle beats its own price |

For options, dollar exposure is delta x 100 x contracts x share price at entry,
fixed for the life of the trade. `event` trades with a direction use the SPY
control.

Trades that overlap are not independent, so they are grouped into **clusters**:
by entry day for gamma, by entry week for the others. A cluster's excess is the
sum of its trades' excess. All statistics use clusters.

Whole-account return against SPY and against `agent_coin` (both as %, over the
same days) is reported next to this. It answers a different question: was
holding this agent better than holding the index.

## Reviews

Counted from the first paper day. With a start on 2026-12-09:

| Review | Date | May decide |
|---|---|---|
| Health | 4 weeks: 2027-01-06 | Bugs, missed wake-ups, rule breaks, costs. Retire only for those. **No verdict on profit** |
| First verdict | 3 months: 2027-03-10 | Candidate, or carry on, or retire |
| Final verdict | 6 months: 2027-06-09 | Confirmed, or retire |

Looking at the dashboard in between is fine. Acting on it is not.

**Candidate** (from the first verdict on), all of:

1. At least 20 clusters.
2. Mean excess above zero with t >= 2.0.
3. Mean excess still above zero without the best cluster.
4. Net profit above zero, not only better than the control.
5. Never past the 30% drawdown limit.

**Confirmed**: a candidate that, at a later review with at least 20 **new**
clusters, meets all five again on all its clusters, and whose new clusters alone
have mean excess above zero.

**Retire** (mode `"off"`, book closed, record kept):

- past the 30% drawdown, or
- at a verdict with at least 20 clusters, mean excess below zero with t <= -2.0, or
- at the final verdict, not confirmed and with at least 20 clusters.

**Not enough data**: fewer than 20 clusters at the final verdict. The agent may
run on as an experiment, but nothing is concluded from it and it cannot move to
real money. This is the likely result for yolo, fundamentals and event, and it
is not a failure of the agent.

### Why these numbers

Simulated before any fill: six agents with no skill, 20,000 repeats.

| Rule | Chance that at least one unskilled agent passes |
|---|---|
| t >= 2.0, one look at 20 clusters | about 16% |
| t >= 2.0, either of two looks | about 25% |
| **t >= 2.0 at both looks (this rule)** | **about 5%** |

With the one-sided payoff of bought options the figures are lower (under 1% for
this rule), so the table is the cautious case. The price is patience. At 40
clusters, one look at t >= 2.0 catches a strong edge (0.5 standard deviations
per cluster) 88% of the time, a fair one (0.3) half the time and a small one
(0.1) 10% of the time, and needing both looks lowers that. Small edges cannot be
found at this pace.

If more than seven agents or versions have ever run on paper, the bar becomes
the square root of 2 ln K, with K the number ever started, retired ones included.

## Freeze

Changing an agent's persona, model, tools, wake-up times, briefing or risk
settings makes a **new version**: new name suffix, clock at zero, and it counts
towards K. Bug fixes that stop it from working as written, and changes to the
shared cards, do not, but each is logged below with its date. The model is
pinned to a full model id, because an alias can change underneath a running
test.

An agent is never paused, re-funded or restarted because of its results.

## The forum

Added 2026-12-24 on the owner's decision. After the close the six agents take one
turn each on a shared forum: they read the day's journals and the recent posts,
and reply, share a finding or offer an idea. The point is to learn whether
sharing ideas helps, without spoiling the test of the six:

- **The six never see the forum when they trade.** Posts and discussion turns are
  kept out of the journal, the wake-up log and the token count, which are what
  their briefings, schedule and daily cap are built from. A test compares each
  one's briefing with and without posts. So this is not a new version of any of
  them, and their clocks keep running. Showing them the forum would be.
- **A seventh agent, `forum`, trades only on what they post.** It starts at the
  practice stage and needs its own five-day Gate 1 and the owner's yes. Its
  reviews count from its own first paper day. Its question is whether it beats
  its control, and next to that whether it did better than the six over the same
  days.
- **A quant opens and closes the discussion.** It has no account and never trades,
  so it is not an agent under test and doesn't count towards K. It posts a
  scoreboard computed from the books, checks the day's claims against the records,
  and reviews the losing trades after the week's last session. A check is posted
  only if both its quotes, the claim and the record, are really there, and not if a
  later post already made it. The records include expected earnings dates and each
  agent's earlier notes on the trades it still holds. It may propose a test; a rule
  changes only after a test on new data, with the bar written down first. The six
  don't see it when they trade.
- It is the seventh agent to run, so the pass mark stays at t >= 2.0. An eighth
  agent or version raises it for all (see "Why these numbers").
- Changing how the discussion is held (its members, prompt, model or timing) once
  `forum` is on paper changes what that agent reads, so it makes a new version of
  `forum`, not of the six.

## Gate 2: paper to real money

Only a confirmed agent. The owner also needs, from the design spec: journals
reviewed by the owner, order approval by push, a separate lower `risk.live.yaml`,
a kill switch, and a live broker. Automatic 60% positions do not carry over:
`risk_exceptions` are paper only. Nothing here is a recommendation to trade real
money.

## Build first (before any paper fill)

Found while writing this, by reading the code:

1. **Daily equity at the close.** Nothing records it. `agent_daily` stores the
   first equity anyone asks for on a date: it has rows for Saturday 2026-11-28
   and for 2026-12-01 before the open. Returns, drawdown and the daily-loss limit
   need a fixed point.
2. **Controls at each fill.** Store delta, the share price, SPY's price and, for
   gamma, the other side's bid and ask. They cannot be rebuilt later: there is no
   option history.
3. **Exits that don't depend on a wake-up.** A stop is required in the journal,
   but nothing enforces it. It is only looked at when the agent next wakes, 2 to
   4 times a day. Gamma's last slot is 14:30, so a skipped or failed run leaves a
   same-day option to expire. Proposal: the runner enforces the journal stop, and
   closes gamma's positions at 15:30.
4. **Expired options with no closing price are booked at zero**, so a failed
   quote becomes a total loss. Wait and retry instead.
5. **Pin the model** (the settings say `sonnet`).
6. **The review script**, which computes everything above, tested on made-up
   trades before real ones exist.

## Log

- 2026-12-01: shared Market card fixes #45 (VIX term class in words) and #46
  (previous-session readings marked), before any paper fill.
- 2026-12-01: the six "Build first" pieces, before any paper fill. How they read
  the rules: an option's stop is a share price or a premium, whichever it is
  nearer to in ratio at entry; a straddle is stopped only on both premiums
  together; a stop on the wrong side of the entry price is not enforced. A buy
  whose control data is missing is refused. Options fill, and are marked, only at
  a real bid or ask, never at the last trade. Delta is read from the quote,
  because Yahoo's own volatility can be empty. Expiries settle 20 minutes after
  the close. The model is pinned to claude-sonnet-5-5, what `sonnet` already ran.
- 2026-12-01, found while testing: candidate condition 3 (without the best
  cluster) is implied by t >= 2.0 and never decides anything by itself. Left as
  approved.
- 2026-12-01: bug fix #49. The token cap's estimate of the next wake-up was a mean,
  so one outlier locked fundamentals out at zero tokens used. Now the median, and
  the day's first wake-up is never refused on it.
- 2026-12-01: reasoning effort set to `xhigh` for all six, before any paper fill.
  It had been left to the service's default, which stopped thinking that evening:
  the day's last four wake-ups looked nothing up, with the same code, settings and
  model id. Stored wake-ups replayed at `high` and `xhigh` looked things up again;
  `xhigh` came closest to the earlier depth (one replay per agent, after hours).
  Each run now records its effort, thinking tokens and lookups, and the Gate 1
  report names wake-ups that looked nothing up. That is a note, not a fifth
  condition. Effort counts as a model setting under Freeze.
- 2026-12-01: the practice week starts over for all six, 2026-12-02 to 2026-12-08
  (owner's decision). The agents of 11-30 and 12-01 ran on the old setting, so
  their two days count for nothing, passes and failures alike.
- 2026-12-08: Gate 1 for 2026-12-02 to 2026-12-08 (`agent_review.py --gate1`).
  All six ran at least 90% of their wake-ups. Gamma broke its token cap
  (222,299 on 12-07: one 113k wake-up started with about 91k left) and fails
  condition 4. Hand checks: momentum's PG facts match market data (6-month high,
  20- and 50-day averages, 20-day move); fundamentals buys 1 MSFT share, about 9%
  of equity, under its 10-18% band, and its MSFT and GOOGL figures were not
  checked against their sources; yolo set its CRM stop at 170.50 "below the crash
  low of 171.87", a figure from a news report, while CRM traded near 167.9 at the
  open that day, so the stop sat above the real low. Event looked nothing up on
  five wake-ups, each with thinking above zero (it reused earlier lookups).
  Owner's decision: momentum, contrarian, fundamentals, yolo and event pass and
  start paper fills together on 2026-12-09. Their "vs SPY/VWCE" counts from that
  day (`paper_from`). Gamma stays in practice: it gets a fix (the token cap ends
  a wake-up instead of only refusing to start one) and a fresh five-day week from
  the day the fix is live. Before the start: leverage-aware risk gate #58 merged.
- 2026-12-09: the token cap now ends a wake-up instead of only refusing to start
  one (`agents/token_meter.py`). Each wake-up may use the cap minus what the agent
  used today. Near that limit (the last 30k, or two of the wake-up's largest calls
  if more) every tool but `write_journal` is refused, so the agent journals what
  it has and finishes; at the limit the runner stops it and records the run as
  `capped`. Applies to all six. Checked once with the real model on a copy of the
  database (momentum, allowance forced to 20k): lookups refused, journal written,
  run stopped as `capped`. Gamma's fresh practice week: 2026-12-10 to 2026-12-16,
  Gate 1 for gamma after the close on 12-16.
- 2026-12-10: owner's decision: gamma passes Gate 1 on the 2026-12-02 to 2026-12-08
  week after all. The cap overrun (222,299 on 12-07, one day of five) was judged
  acceptable, and the 12-09 fix now stops a wake-up at the cap. The fresh practice
  week and the 12-16 Gate 1 are cancelled. Gamma starts paper fills on 2026-12-10
  from its 14:30 wake-up (the three before it that day ran as practice), with its
  cap unchanged at 200,000; its "vs SPY/VWCE" counts from that day.
- 2026-12-24: the forum and the seventh agent (`forum`, practice), as described under
  "The forum". Nothing the six are given changed. Tried once on a copy of the database
  with the real model: about 65k tokens for a discussion of all six, capped at 120,000
  a day. `forum` wakes at 10:25 and 14:00, times no other agent uses, with a cap of
  150,000 tokens.
- 2026-12-24: the quant joins the forum, before the practice week of `forum` starts
  (2026-12-28), and that agent's persona gains one line: a fact check beats the claim
  it corrects. Nothing the six are given when they trade changed. Tried on copies of
  the database with the real model: it found the one loose claim already known in the
  test discussion, and in a second run all three false claims planted there, without
  touching two true ones. A fact check costs about 14,000 tokens, a weekly review
  about 4,000.
- 2026-12-25: two fixes to the quant's fact check, before the practice week of `forum`
  starts. On 2026-12-24 it missed a wrong Microsoft report date ("the Feb report",
  expected around January 27) because it saw neither earnings dates nor older
  journals, and it repeated a correction Contrarian had already made. It now gets
  both, and drops a check that a later post already made. Replayed on a copy of the
  database with the real model: the repeat was dropped in both runs, but the report
  date was still missed. So the prompt now says outright that a wrong month counts,
  notes that date a report are always kept, and the earnings line says who plans to
  hold past the report. Replayed again: it caught the date in both runs, and left it
  alone in a third where the post had it right. A fact check now costs about 22,000
  tokens. Nothing the six are given when they trade changed.
