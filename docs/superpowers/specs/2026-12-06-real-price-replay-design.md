# Real-price replay — design and pre-registration

Date: 2026-12-06. Status: scope approved in conversation ("go ahead with the full scope":
the morning strategies vs the coin flip, alternative exits, and selling premium). The
test list, fill rules and verdict rules below are frozen when this file is committed,
before any option price has been looked at. Nothing is added after results are seen.

## Goal

Answer three questions on **real SPY/QQQ 0DTE option prices** instead of the
Black-Scholes simulation behind every result so far:

1. **Direction:** do the morning signals still beat the coin flip, and does the trade
   make money after the real spread and fees?
2. **Exits:** do the current exits (+50% / −35%, trailing stop, late-session stop, 15:30
   cutoff) help or hurt, compared with three simple alternatives?
3. **Selling:** does selling defined-risk premium make money, given that buying a call
   every morning (null_call) reliably loses?

Out of scope: any change to the worker, the autopilot, the rule-based agents or the LLM
agents. A pass becomes a pre-registered lab strategy or paper agent in a separate change,
with the user's go-ahead.

## 1. Data

| Part | Source | Notes |
|---|---|---|
| Share minute bars | existing cache (`data/history.py`, Alpaca SIP) | Signals, strike choice, sessions. Unchanged. |
| Option minute bars | Alpaca `v1beta1/options/bars`, `timeframe=1Min`, the free key | Fields used: `vw` (minute VWAP), `n` (trade count), `t`. Probed 2026-12-05: real trades for SPY/QQQ 0DTE from 2024-02-16 to the previous session. No bid/ask history on the free plan (`/options/quotes` → 404). |
| Spreads | the app's own `quote_snapshots` (ATM bid/ask, since 2026-07-31) | Used only for the half-spread `h` (section 2). |
| Fees | `config costs` via `paper_trading.costs.round_trip_fees` | Per leg, 1 contract per leg. |

- **Window:** the first session where both tickers have 0DTE bars, through **2026-12-04**
  (the last session before this file was committed). Expected start 2024-02-16; the
  coverage check (below) fixes it. About 700 sessions.
- **Only the needed contracts are fetched.** Per ticker-day, computed from the share bars
  with the rules in section 3: the ATM call and put at 10:00 and at 10:30, the two wings at
  ±W and the two condor short strikes at ±0.5% (10:30). About 10 symbols per ticker-day,
  09:30–16:00 bars. Cached under `<data dir>/history/options/{ticker}_{yyyy}.csv.gz`, only
  missing days fetched. Never under AppData; keys never printed.
- **Coverage check (hard stop, run before any result is computed).** A ticker-day is
  usable only if the ATM call and put each have a bar within the entry rule (section 2)
  at both 10:00 and 10:30. Unusable days are excluded and counted. If a ticker loses more
  than 20% of a calendar year, that ticker-year is dropped and reported. **If fewer than
  400 days remain with at least one usable ticker, stop: no results are computed.** (The
  probe saw only 7 trades in one 2024 QQQ minute, so thin early QQQ data is a real risk.)

## 2. Fills and marks (all tests)

Minute m = m minutes after 09:30. A signal decided at minute m uses share bars up to
m−1 (the existing definitions); the trade enters on the option bar **starting at m**.

- **Leg price** at minute m = that minute's `vw`. If the entry minute has no bar, use the
  first bar up to 3 minutes later; if none, the ticker-day is skipped for that test
  (counted).
- **Buy fill** = `vw + h`; **sell fill** = `vw − h`. `h` = half the median ATM bid-ask
  spread for that ticker in the app's quote log since 2026-10-20, per time bucket (entry
  10:00 / 10:30, exit). Measured 2026-12-06: SPY $0.01 spread everywhere (h = $0.005);
  QQQ $0.02 at 10:00 and 10:30 (h = $0.01), $0.01 at 15:30 (h = $0.005). `research.py
  calibrate-options` recomputes and prints them; the values used are written in the report.
  Wing and condor legs use the same `h` (no out-of-the-money quote history).
- **Stress test:** every test is also run with `3h` on every leg, and with `h = 0`
  (optimistic bound). Reported, not part of the verdict, except the "robust" flag: a pass
  that stays net positive at `3h`.
- **Fees:** `round_trip_fees(1, costs)` per leg.
- **Marks while open:** long legs at `vw − h`, short legs at `vw + h` (what closing would
  cost). A leg with no bar keeps its last price. Exits are checked only on minutes where
  every leg has printed within the last 5 minutes. The exit fills at the mark of the
  minute it fires, the same convention as the app and the simulator.
- **15:30 cutoff:** the 15:30 bar; if missing, the latest bar 15:25–15:29, else the
  first bar up to 15:35, else the ticker-day is dropped (counted).
- **Strikes:** the listed $1 strike nearest the share price at the decision minute. If
  that strike has no bars, the ticker-day is skipped (no substitute strike).

## 3. The tests (12, pre-declared)

Signals, unchanged and computed by the existing code from share bars:
`gap_behaviour` and `orb15` at 10:00 (`session_lab`), `trail30` and `orb15` at 10:30
(`intraday_lab`), `confirmed` at 10:30 (`signals/morning.confirmed_score`). Follow side
only, since the fades lost everywhere. A score of 0 or None stands aside.

Exit set **E0** = the current lab/agent exits: `profit_target_pct 50, stop_loss_pct −35,
trailing_activate_pct 40, trailing_stop_pct 20, late_session_minutes 90,
late_session_stop_pct −20, time_cutoff_minutes_before_close 30`, run through the app's own
`paper_trading.engine.evaluate_exit`.

### A. Direction on real prices: 5 tests

ATM single option, E0. One test per signal: `gap_behaviour`@10:00, `orb15`@10:00,
`trail30`@10:30, `orb15`@10:30, `confirmed`@10:30.

- **Return** = % of premium paid, after spread and fees.
- **Excess** = the signal's return − the average of the ATM call and put bought at the same
  minute on the same ticker and day (the coin flip), as in every earlier study.

### B. Exits: 3 tests

On `trail30`@10:30, the autopilot switch rule's candidate and the signal with the most
days. Each alternative is compared with E0, paired on the same ticker and day:

| Set | Rule |
|---|---|
| E1 hold | no target, no stop, no trailing, no late stop; out at 15:30 |
| E2 early out | E0, but the time cutoff is 11:30 (`time_cutoff_minutes_before_close 270`): the share study found the edge lives in the first stretch after entry |
| E3 target only | +50% target and the 15:30 cutoff; no stop, trailing or late stop |

The same four sets are also run on the coin-flip trade (descriptive: what the exit
mechanics cost with no direction call).

### C. Selling premium: 4 tests

Entered at 10:30 every usable day, both tickers, defined risk. Width
**W = 1% of the share price at 10:30, rounded to the nearest $1** (about $5–7).
K = the ATM strike.

| Test | Position | Exit |
|---|---|---|
| C1 iron butterfly, held | sell the K call and K put; buy the K+W call and K−W put | 15:30 |
| C2 iron butterfly, managed | as C1 | close once the profit reaches 50% of the credit, or the loss reaches 100% of the credit; else 15:30 |
| C3 iron condor, held | sell calls and puts at the strikes nearest ±0.5%; buy wings at the strikes nearest ±1% | 15:30 |
| C4 directional credit spread, held | `trail30`@10:30 up → sell the K put, buy the K−W put; down → sell the K call, buy the K+W call; stands aside on 0/None | 15:30 |

- **Return** = P&L ÷ maximum risk (wing width − credit received, × 100), after spreads on
  every leg and fees on every leg.
- C4 is also shown against a coin-flip credit spread (random side, same days),
  descriptive only.

## 4. Evaluation and verdicts

- **One observation per day:** SPY and QQQ averaged where both trade (they are highly
  correlated). Days where a test stands aside on both tickers are skipped.
- **Periods:** calendar years 2024 (from the start), 2025, 2026.
- **Noise floor:** 12 tests → t ≥ √(2·ln 12) ≈ **2.23**, one floor for all three families.
- **A (direction):**
  - PASS = excess t ≥ 2.23 AND excess positive in all three years AND mean net return > 0.
  - INCONCLUSIVE = the t-stat or the every-year condition, not all three.
  - FAIL = neither.
- **B (exits):** paired daily difference (Ex − E0) in net return.
  - BETTER = t ≥ 2.23 AND positive in all three years.
  - WORSE = t ≤ −2.23.
  - NO DIFFERENCE SHOWN = otherwise.
- **C (selling):**
  - PASS = mean net return t ≥ 2.23 AND positive in all three years.
  - INCONCLUSIVE = one of the two.
  - FAIL = neither.
  - Always reported beside it: the worst day, the average of the worst 5% of days, and the
    deepest drawdown at 1 lot. The window includes the August 2024 and April 2025 selloffs.
- **Power, stated before the run:** a trade's return varies by roughly 40% of premium.
  Over about 700 days the standard error is about 1.5%. The simulated edges of +2–3% a
  trade would give t ≈ 1.4–2.0, so **family A will probably be INCONCLUSIVE even if the
  edge is real**. Its most useful outputs are the real net level (do costs eat it?) and
  the simulator check. Families B and C are paired or larger effects, with better odds.
- **Overlap with earlier work, plainly:** the 2024–2026 share moves were part of the
  2016–2026 sample the signals were chosen on, so the direction part of family A is not
  fully out of sample. What is new is real option prices and costs. Families B and C were
  never tested before.

### Descriptive only (not part of any verdict)

- **Simulator check:** the existing Black-Scholes label (calibrated k, h) against the real
  replay on the same days, for the ATM call, put and `trail30` trade with E0: mean
  difference, correlation of returns, exit-reason agreement. This says how far the
  2016–2026 simulated results can be trusted.
- **Controls:** coin flip, always-call and always-put at 10:00 and 10:30 with E0.
- **Cost breakdown:** spread and fees as % of premium (or of max risk) per structure.
- Per-ticker rows, the `3h` and `h = 0` rows, and win rates.
- **Lab cross-check:** replay vs the lab's own honest-fill trades (from 2026-10-20) on the
  same days, signal and ticker. A large gap gets investigated before the report is
  written.
- **Days after 2026-12-04:** reported separately as "since the plan", never pooled into
  the verdicts.

## 5. What happens with the results

- **A PASS:** evidence for the morning rule on real prices; feeds the autopilot switch
  discussion (`autopilot_promotion`). Nothing switches by itself.
- **B BETTER:** a lab twin of `morning_trail_1030` with that exit, pre-registered in a
  separate change. The live agents keep E0 until it holds forward.
- **C PASS (robust at 3h):** a selling paper agent, proposed to the user, pre-registered,
  with its own $10,000 and the usual guard rails. It needs the paper engine to support
  multi-leg positions first, which is a separate piece of work.
- **Everything FAILS:** written up plainly; the morning effect is then a basis-point
  curiosity that options can't harvest at retail costs.

## 6. Build

1. `data/option_history.py`: OCC symbol builder, Alpaca option-bar fetch with
   pagination, per-day needed-contract list, cache, coverage report.
   `research.py fetch --options` and `research.py calibrate-options`. Coverage check runs
   and is reviewed first.
2. `analytics/option_replay.py` (pure): leg pricing and fills, single-leg trades through
   `evaluate_exit`, multi-leg positions with the C exits, max-risk returns, daily
   outcomes, year-period verdicts. It reuses `session_lab._t` / `noise_floor`.
3. `research.py realprice [--report PATH]`.
4. Unit tests, no network:
   - OCC symbols;
   - strike and wing selection;
   - the next-bar entry rule and the skip after 3 minutes;
   - carrying a missing bar forward, and the 5-minute freshness rule for exits;
   - fills with h, 3h and 0;
   - fees per leg;
   - butterfly, condor and credit-spread max risk and P&L;
   - the managed exit triggers;
   - E1–E3 configs through `evaluate_exit`;
   - the year verdicts;
   - the coverage-check stop;
   - Alpaca response parsing and pagination with a fake session.
5. Run, append "Real-price replay" to `SIGNAL_RESEARCH.md`, PR.
