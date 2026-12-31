# Signal research — 2026-10-19

Does any of ten pre-declared signals improve **the autopilot's trade** (10:00 ET ATM
0DTE option on SPY/QQQ, autopilot exits) over the blind trade? Design:
`docs/superpowers/specs/2026-10-19-signal-research-lab-design.md`. Tools: `research.py`,
`analytics/option_sim.py`, `analytics/session_lab.py`, `data/history.py`.

**Status:** complete — calibration, label check (PASS) and the 2016→now run. One signal
passes; see Results.

## Finding 1: the app's option quotes are 15 minutes behind the share price

Correlation of 1-minute changes in the recorded ATM option price with the share-price
change N minutes earlier (`python research.py calibrate`, ~9,000 quote pairs per ticker):

| Lag | 0 | 5 | 10 | 14 | **15** | 16 | 20 |
|---|---|---|---|---|---|---|---|
| SPY | +0.00 | +0.02 | −0.01 | +0.26 | **+0.69** | +0.22 | +0.01 |
| QQQ | +0.01 | +0.03 | −0.03 | +0.22 | **+0.69** | +0.19 | +0.01 |

Yahoo's option chain is delayed 15 minutes; the share price the signals read is not.
Every paper fill — real autopilot and shadow lab — was priced off where the share was
15 minutes earlier. A signal that follows the last 15 minutes of movement therefore
buys the option cheap and watches the stale quote "catch up" — a gain no real trade gets.
A signal that fades the move gets the mirror-image penalty.

## Finding 2: that delay explains the lab's follow-vs-fade pattern

The trade simulator, priced the way the app priced (15-minute delay), reproduces 825
closed SPY/QQQ shadow trades (reversal exits excluded) — so the model is right:

| | Exit matches real (target/stop/other) | Mean return: simulated vs real | Correlation |
|---|---|---|---|
| With the app's 15-min delay | **90%** | +7.1% vs +7.2% | +0.79 |
| Real-time pricing | 61% | +3.9% vs +7.2% | +0.25 |

**Label check: PASS** (needs ≥ 75% exit match and mean within 5 points).

Re-priced in real time, the same entries look completely different (mean return per
trade; strategies with ≥ 10 replayable trades):

| Strategy | Real (paper) | Simulated, delayed | Simulated, real time |
|---|---|---|---|
| persistent | +27.3% | +32.0% | −2.6% |
| spy_technicals | +27.0% | +20.9% | +3.6% |
| autopilot_point | +19.7% | +34.9% | +3.4% |
| baseline | +18.6% | +22.5% | +2.8% |
| signal_ungated | +11.6% | +8.1% | −16.2% |
| contrarian | −7.4% | −8.7% | +14.9% |
| fade_conviction | −20.3% | −15.8% | +5.8% |
| inv_persistent | −22.4% | −27.0% | +23.2% |
| null_call | −24.9% | −19.6% | +11.1% |

Every follow-the-signal strategy's paper edge disappears in real time; the fade
strategies flip from losing to winning. The fade numbers are small samples and are NOT
evidence that fading works — that is what the 2016→now run tests. What they do show:
**the July–October paper record (including the 9-of-10 autopilot streak and the
"signal adds ~$15/trade" estimate) measured the quote delay, not the signal.**

## Calibration (used by the label)

- 0DTE implied vol at 10:00 ≈ **1.01 × VIX** (SPY, 164 quotes; middle half 0.90–1.14)
  and **1.49 × VIX** (QQQ, 165 quotes; 1.32–1.79), inverted against the share price
  15 minutes before each quote.
- Typical ATM spread at 10:00: **$0.01** on both.

## Results (2016-01 → 2026-10-16, run 2026-10-19)

5,426 ticker-sessions, 5,412 labelled (14 incomplete or half-days skipped); 20 sessions of
history before any signal scores. Excess = the signal's return minus the coin-flip average
of the call and the put, % of premium per trade, one observation per day (SPY and QQQ
averaged). Noise floor for 20 tests: t = 2.45.

### Verdict

**One pass: `gap_behaviour`, follow** — on days that gap at least a normal amount, trade in
the direction the first 30 minutes moved (whether that extends or fills the gap).
**+3.0% of premium per trade over the coin flip, t = 2.93, positive in all four periods.**

The near-misses are the same idea measured differently — "the 09:30–10:00 move continues":
`orb15` (+2.3%, t 2.18), `opening_drive` (+1.4%, t 1.85), `vwap` (+1.3%, t 1.80) and the live
`technicals` benchmark (+1.0%, t 1.40, negative since 2025). Every fade of them loses.
Everything else (gap direction, prior-day levels, QQQ-vs-SPY, early volatility, VIX change)
is noise.

### How much to believe it

- **The excess is robust to the volatility calibration** — the one input fitted on
  2026 data and applied back to 2016. With implied vol scaled ×0.8 / ×1.0 / ×1.2,
  `gap_behaviour` stays PASS (+3.5% / +3.0% / +3.2%, t 3.24 / 2.93 / 3.26); `orb15` passes at
  ×0.8 and ×1.2 and narrowly misses at ×1.0 (t 2.46 / 2.18 / 2.53).
- **The net return is not trustworthy.** Even the blind trade comes out positive since 2022
  in the simulation (coin flip +3.5% in 2022–24 at ×1.0, +2.0% at ×1.2), and real buyers of
  same-day options usually lose. Constant volatility, no smile, and a 1-cent spread with no
  slippage flatter the absolute level; they cancel out of the excess (both sides are priced
  the same way). So: the simulation can say a signal beats the coin flip; it cannot say the
  trade beats its costs. Real-time quotes have to answer that.
- **It is fading.** `gap_behaviour` was +3.9 / +5.0 / +1.5 / **+0.3**% across the four
  periods; `opening_drive` and `vwap` show the same decline. Possibly the rise of same-day
  options trading since 2022 changed how the morning move carries through.
- **It is small.** +3% of a ~$1.50 premium is ~$4.50 a contract — roughly a tenth of the
  ~$32 per trade the 15-minute quote delay was adding to the paper record.

### Next

1. Make the live lab's fills honest before promoting anything — a follow-the-morning-move
   strategy measured on 15-minute-stale fills would look great for the wrong reason (Finding 1).
   Either real-time quotes (IBKR) or fills corrected for the share's move in the last 15 minutes.
2. Then pre-register `gap_behaviour` (follow) as a shadow strategy computed live, with
   `orb15` (follow) alongside as the runner-up, and let them run against `null_coin`.
3. Re-run this test on fresh months only (2026-11 →) as the out-of-sample check — no new
   signals added to this list.

### Full tables

Sessions: {'sessions': 5426, 'incomplete or half-day': 14, 'labelled': 5412}

Calibration: k = {"SPY": 1.0096081135083783, "QQQ": 1.4949343065966956}, half-spread = {"SPY": 0.0050000000000000044, "QQQ": 0.0050000000000000044}

Blind trade (return on premium per trade; level not trustworthy, see above):

| Period | Ticker-sessions | Coin flip | Always call | Always put |
|---|---|---|---|---|
| 2016-2018 | 1502 | -1.9% | -1.6% | -2.2% |
| 2019-2021 | 1508 | +0.2% | -0.3% | +0.7% |
| 2022-2024 | 1504 | +3.5% | +1.4% | +5.7% |
| 2025-now | 898 | +2.4% | +3.0% | +1.8% |

All 20 tests (noise floor t = 2.45); per-period cells are mean excess % (days):

| Signal | Side | Days | Excess/trade | t | 2016-2018 | 2019-2021 | 2022-2024 | 2025-now | Net since 2022 | Win % | Verdict |
|---|---|---|---|---|---|---|---|---|---|---|---|
| gap_behaviour | follow | 1559 | +3.0% | +2.93 | +3.9 (431) | +5.0 (438) | +1.5 (438) | +0.3 (252) | +4.5% | 49 | **PASS** |
| orb15 | follow | 1587 | +2.3% | +2.18 | +1.2 (438) | +3.1 (435) | +3.5 (428) | +1.2 (286) | +4.8% | 48 | **INCONCLUSIVE** |
| opening_drive | follow | 2691 | +1.4% | +1.85 | +1.5 (733) | +2.0 (756) | +1.2 (753) | +0.4 (449) | +4.0% | 46 | **INCONCLUSIVE** |
| vwap | follow | 2712 | +1.3% | +1.80 | +1.1 (754) | +1.6 (756) | +1.8 (753) | +0.3 (449) | +4.3% | 47 | **INCONCLUSIVE** |
| technicals | follow | 2712 | +1.0% | +1.40 | +1.0 (754) | +1.6 (756) | +1.5 (753) | -0.7 (449) | +3.7% | 46 | **FAIL** |
| prior_levels | fade | 2711 | +0.8% | +1.12 | +1.0 (753) | -1.0 (756) | +1.4 (753) | +2.7 (449) | +4.9% | 46 | **FAIL** |
| rel_strength | follow | 2680 | +0.2% | +0.61 | +0.3 (728) | +1.4 (752) | -1.0 (751) | +0.1 (449) | +2.5% | 45 | **FAIL** |
| drive_by_vol | fade | 2691 | +0.3% | +0.41 | -1.2 (733) | -0.0 (756) | +1.5 (753) | +1.1 (449) | +4.4% | 46 | **FAIL** |
| gap_direction | fade | 2691 | +0.3% | +0.36 | +0.0 (733) | -1.9 (756) | +1.7 (753) | +1.8 (449) | +4.9% | 45 | **FAIL** |
| vix_change | follow | 2701 | +0.2% | +0.30 | -0.6 (751) | +2.1 (753) | +0.1 (749) | -1.2 (448) | +2.7% | 45 | **FAIL** |
| vix_change | fade | 2701 | -0.2% | -0.30 | +0.6 (751) | -2.1 (753) | -0.1 (749) | +1.2 (448) | +3.4% | 45 | **FAIL** |
| gap_direction | follow | 2691 | -0.3% | -0.36 | -0.0 (733) | +1.9 (756) | -1.7 (753) | -1.8 (449) | +1.3% | 45 | **FAIL** |
| drive_by_vol | follow | 2691 | -0.3% | -0.41 | +1.2 (733) | +0.0 (756) | -1.5 (753) | -1.1 (449) | +1.7% | 44 | **FAIL** |
| rel_strength | fade | 2680 | -0.2% | -0.61 | -0.3 (728) | -1.4 (752) | +1.0 (751) | -0.1 (449) | +3.7% | 45 | **FAIL** |
| prior_levels | follow | 2711 | -0.8% | -1.12 | -1.0 (753) | +1.0 (756) | -1.4 (753) | -2.7 (449) | +1.2% | 44 | **FAIL** |
| technicals | fade | 2712 | -1.0% | -1.40 | -1.0 (754) | -1.6 (756) | -1.5 (753) | +0.7 (449) | +2.4% | 44 | **FAIL** |
| vwap | fade | 2712 | -1.3% | -1.80 | -1.1 (754) | -1.6 (756) | -1.8 (753) | -0.3 (449) | +1.8% | 43 | **FAIL** |
| opening_drive | fade | 2691 | -1.4% | -1.85 | -1.5 (733) | -2.0 (756) | -1.2 (753) | -0.4 (449) | +2.2% | 44 | **FAIL** |
| orb15 | fade | 1587 | -2.3% | -2.18 | -1.2 (438) | -3.1 (435) | -3.5 (428) | -1.2 (286) | -0.2% | 42 | **FAIL** |
| gap_behaviour | fade | 1559 | -3.0% | -2.93 | -3.9 (431) | -5.0 (438) | -1.5 (438) | -0.3 (252) | +2.3% | 42 | **FAIL** |

Descriptive only - same tests restricted to |score| >= 0.5:

| Signal | Side | Days | Excess/trade | t | 2016-2018 | 2019-2021 | 2022-2024 | 2025-now | Net since 2022 | Win % | Verdict |
|---|---|---|---|---|---|---|---|---|---|---|---|
| gap_behaviour | follow | 1010 | +4.0% | +2.92 | +5.0 (278) | +5.8 (278) | +4.1 (280) | -1.0 (174) | +5.4% | 50 | **INCONCLUSIVE** |
| orb15 | follow | 793 | +4.0% | +2.61 | +3.9 (177) | +3.3 (228) | +4.4 (233) | +4.7 (155) | +7.9% | 50 | **PASS** |
| opening_drive | follow | 1726 | +2.5% | +2.44 | +2.1 (474) | +3.1 (487) | +4.3 (479) | -0.7 (286) | +5.6% | 49 | **FAIL** |
| technicals | follow | 528 | +4.0% | +2.01 | +5.4 (90) | +4.5 (143) | +6.1 (183) | -1.1 (112) | +7.7% | 51 | **FAIL** |
| vwap | follow | 622 | +2.1% | +1.15 | +2.4 (117) | +4.2 (175) | +1.9 (203) | -0.8 (127) | +5.4% | 49 | **FAIL** |
| vix_change | fade | 1101 | +0.8% | +0.59 | +4.5 (306) | -5.1 (340) | -0.5 (272) | +7.2 (183) | +5.2% | 46 | **FAIL** |
| drive_by_vol | follow | 1726 | +0.5% | +0.51 | +2.9 (474) | +1.5 (487) | -1.4 (479) | -1.8 (286) | +1.6% | 45 | **FAIL** |
| rel_strength | follow | 819 | +0.2% | +0.27 | +0.5 (249) | +1.5 (237) | -2.0 (219) | +0.7 (114) | +2.5% | 46 | **FAIL** |
| prior_levels | follow | 2201 | +0.2% | +0.21 | -0.4 (609) | +2.0 (636) | -1.0 (592) | -0.1 (364) | +2.7% | 46 | **FAIL** |
| gap_direction | follow | 1559 | +0.1% | +0.08 | -0.4 (431) | +2.7 (438) | -0.9 (438) | -2.0 (252) | +2.1% | 46 | **FAIL** |
| gap_direction | fade | 1559 | -0.1% | -0.08 | +0.4 (431) | -2.7 (438) | +0.9 (438) | +2.0 (252) | +4.7% | 45 | **FAIL** |
| prior_levels | fade | 2201 | -0.2% | -0.21 | +0.4 (609) | -2.0 (636) | +1.0 (592) | +0.1 (364) | +4.0% | 45 | **FAIL** |
| rel_strength | fade | 819 | -0.2% | -0.27 | -0.5 (249) | -1.5 (237) | +2.0 (219) | -0.7 (114) | +4.7% | 44 | **FAIL** |
| drive_by_vol | fade | 1726 | -0.5% | -0.51 | -2.9 (474) | -1.5 (487) | +1.4 (479) | +1.8 (286) | +4.7% | 45 | **FAIL** |
| vix_change | follow | 1101 | -0.8% | -0.59 | -4.5 (306) | +5.1 (340) | +0.5 (272) | -7.2 (183) | -0.1% | 45 | **FAIL** |
| vwap | fade | 622 | -2.1% | -1.15 | -2.4 (117) | -4.2 (175) | -1.9 (203) | +0.8 (127) | +3.7% | 45 | **FAIL** |
| technicals | fade | 528 | -4.0% | -2.01 | -5.4 (90) | -4.5 (143) | -6.1 (183) | +1.1 (112) | +1.0% | 43 | **FAIL** |
| opening_drive | fade | 1726 | -2.5% | -2.44 | -2.1 (474) | -3.1 (487) | -4.3 (479) | +0.7 (286) | +0.7% | 42 | **FAIL** |
| orb15 | fade | 793 | -4.0% | -2.61 | -3.9 (177) | -3.3 (228) | -4.4 (233) | -4.7 (155) | -1.2% | 42 | **FAIL** |
| gap_behaviour | fade | 1010 | -4.0% | -2.92 | -5.0 (278) | -5.8 (278) | -4.1 (280) | +1.0 (174) | +1.1% | 41 | **FAIL** |

---

# Intraday + events — 2026-10-20

Does a direction signal help **later in the session**, and do the edges hold or break **by
weekday and on scheduled events**? Spec:
`docs/superpowers/specs/2026-10-20-intraday-events-research-design.md`; tool:
`python research.py intraday` (`analytics/intraday_lab.py`). Same label, data and verdict
rules as above; 32 pre-declared main tests (noise floor t = 2.63).

## Verdict

- **The edge is a morning effect and is gone by midday.** Two passes, both at 10:30:
  - `trail30` follow — trade the 10:00→10:30 move: **+2.1% per trade, t 3.01**, and the most
    stable result so far (+2.3 / +1.8 / +2.4 / +2.0 across the four periods).
  - `orb15` follow at 10:30 — the opening-range breakout: **+2.9%, t 3.19**, stronger since
    2022 (+4.9 / +3.8).
  - 11:30: nothing passes (best t 2.17). 13:00 and 14:00: every test within ±1.
  - All of these — and the 10:00 `gap_behaviour` — are one idea, "the morning move
    continues". They win and lose on the same days; one confirmation, not several.
- **No weekday or event breaks any edge.** Slices (13 per edge, noise floor t = 2.26) for
  `gap_behaviour`@10:00, `trail30`@10:30 and `orb15`@10:30: every slice holds or is
  "weaker, not significant". Closest: `orb15`@10:30 on Fed days, −6.4% vs +3.1% elsewhere
  (t −1.92, 62 days) — below the bar, so no stand-down rule.
- **The blind trade gets worse through the day** (coin flip −0.8% at 10:30 → −6.0% at 13:00;
  descriptive only). Trading the afternoon would add cost, not edge.
- **Ignore** the blind trade's +25.9% for a 14:00 entry on Fed days: the simulation prices
  options off the morning VIX, while real 0DTE options are far dearer just before a 2 pm Fed
  statement. It is the case the spec flagged as untrustworthy.

## Event calendar

Compiled 2026-10-20 into `<data dir>/history/events_raw/` from primary sources, every row
with its source URL: FOMC decisions (federalreserve.gov, 90 incl. the three 2020 emergency
actions; the Sunday 2020-03-15 cut tags Monday), CPI and jobs releases (bls.gov archives,
131 each; October 2025 not published during the shutdown), mega-cap earnings for NVDA,
AAPL, MSFT, AMZN, GOOGL, META (company IR/newsroom archives, 262, all after the close,
identical to Yahoo's dates). Spot-checked against 31 independently known dates: all present.
Options expiry, quad witching and month/quarter ends are computed.

## Next (done in the same change)

`morning_trail_1030` and `morning_orb_1030` join `morning_gap` / `morning_orb` in the lab as
pre-registered strategies (QQQ/SPY, autopilot exits, entered 10:31–10:40), computed live by
`signals/morning.py` from Yahoo 15-minute bars — matching the research's values on
Oct 12–16 to within ~0.01.

## Full tables

Event coverage: fomc 2016-01-27..2026-12-09, cpi 2016-01-20..2026-12-10, jobs 2016-01-08..2026-12-04, after_megacap_earnings 2016-02-17..2026-10-29; tagged days: fomc 88, cpi 129, jobs 129, opex 130, quad_witching 43, month_end 130, quarter_end 43, after_megacap_earnings 190

### Main tests: 32 (noise floor t = 2.63)

| Time | Signal | Side | Days | Excess/trade | t | 2016-2018 | 2019-2021 | 2022-2024 | 2025-now | Net since 2022 | Win % | Verdict |
|---|---|---|---|---|---|---|---|---|---|---|---|---|
| 10:30 | orb15 | follow | 2038 | +2.9% | +3.19 | +0.4 (548) | +2.6 (588) | +4.9 (561) | +3.8 (341) | +5.5% | 47 | **PASS** |
| 10:30 | trail30 | follow | 2689 | +2.1% | +3.01 | +2.3 (731) | +1.8 (756) | +2.4 (753) | +2.0 (449) | +3.3% | 46 | **PASS** |
| 10:30 | session_move | follow | 2691 | +1.7% | +2.45 | +0.3 (733) | +0.6 (756) | +3.5 (753) | +2.9 (449) | +4.4% | 46 | **INCONCLUSIVE** |
| 10:30 | vwap | follow | 2712 | +1.7% | +2.39 | +1.5 (754) | +0.8 (756) | +2.6 (753) | +2.0 (449) | +3.5% | 46 | **INCONCLUSIVE** |
| 11:30 | session_move | follow | 2692 | +1.5% | +2.17 | -0.1 (734) | +1.9 (756) | +1.7 (753) | +3.1 (449) | +0.2% | 42 | **FAIL** |
| 11:30 | vwap | follow | 2712 | +1.3% | +1.88 | +1.0 (754) | +1.8 (756) | +2.2 (753) | -0.6 (449) | -0.8% | 41 | **FAIL** |
| 11:30 | orb15 | follow | 2221 | +1.5% | +1.87 | -0.2 (616) | +1.8 (606) | +2.0 (620) | +2.9 (379) | +0.2% | 42 | **FAIL** |
| 11:30 | trail30 | follow | 2691 | +0.9% | +1.33 | +0.2 (733) | +1.6 (756) | +1.5 (753) | -0.1 (449) | -1.1% | 41 | **FAIL** |
| 13:00 | trail30 | follow | 2691 | +0.7% | +0.98 | +1.4 (733) | -0.4 (756) | +1.5 (753) | +0.0 (449) | -1.9% | 37 | **FAIL** |
| 13:00 | vwap | follow | 2712 | +0.6% | +0.82 | +1.5 (754) | +0.2 (756) | -0.7 (753) | +1.7 (449) | -2.6% | 37 | **FAIL** |
| 13:00 | orb15 | follow | 2337 | +0.5% | +0.59 | +1.2 (639) | +0.9 (648) | -0.8 (661) | +0.6 (389) | -3.0% | 38 | **FAIL** |
| 14:00 | vwap | follow | 2712 | +0.3% | +0.44 | +1.0 (754) | -0.2 (756) | +0.9 (753) | -0.6 (449) | -1.7% | 35 | **FAIL** |
| 14:00 | trail30 | fade | 2692 | +0.3% | +0.36 | -0.8 (734) | +1.3 (756) | +0.4 (753) | -0.0 (449) | -1.7% | 35 | **FAIL** |
| 14:00 | session_move | fade | 2691 | +0.2% | +0.28 | +0.0 (733) | +0.9 (756) | +1.8 (753) | -3.3 (449) | -2.1% | 34 | **FAIL** |
| 13:00 | session_move | follow | 2692 | +0.2% | +0.25 | +1.0 (734) | -0.4 (756) | -1.0 (753) | +1.7 (449) | -2.8% | 37 | **FAIL** |
| 14:00 | orb15 | follow | 2355 | +0.2% | +0.22 | +0.6 (653) | -0.9 (658) | +0.1 (655) | +1.5 (389) | -2.2% | 35 | **FAIL** |
| 14:00 | orb15 | fade | 2355 | -0.2% | -0.22 | -0.6 (653) | +0.9 (658) | -0.1 (655) | -1.5 (389) | -3.4% | 34 | **FAIL** |
| 13:00 | session_move | fade | 2692 | -0.2% | -0.25 | -1.0 (734) | +0.4 (756) | +1.0 (753) | -1.7 (449) | -2.8% | 36 | **FAIL** |
| 14:00 | session_move | follow | 2691 | -0.2% | -0.28 | -0.0 (733) | -0.9 (756) | -1.8 (753) | +3.3 (449) | -1.9% | 35 | **FAIL** |
| 14:00 | trail30 | follow | 2692 | -0.3% | -0.36 | +0.8 (734) | -1.3 (756) | -0.4 (753) | +0.0 (449) | -2.2% | 34 | **FAIL** |
| 14:00 | vwap | fade | 2712 | -0.3% | -0.44 | -1.0 (754) | +0.2 (756) | -0.9 (753) | +0.6 (449) | -2.3% | 34 | **FAIL** |
| 13:00 | orb15 | fade | 2337 | -0.5% | -0.59 | -1.2 (639) | -0.9 (648) | +0.8 (661) | -0.6 (389) | -2.5% | 36 | **FAIL** |
| 13:00 | vwap | fade | 2712 | -0.6% | -0.82 | -1.5 (754) | -0.2 (756) | +0.7 (753) | -1.7 (449) | -3.0% | 36 | **FAIL** |
| 13:00 | trail30 | fade | 2691 | -0.7% | -0.98 | -1.4 (733) | +0.4 (756) | -1.5 (753) | -0.0 (449) | -3.8% | 36 | **FAIL** |
| 11:30 | trail30 | fade | 2691 | -0.9% | -1.33 | -0.2 (733) | -1.6 (756) | -1.5 (753) | +0.1 (449) | -2.9% | 39 | **FAIL** |
| 11:30 | orb15 | fade | 2221 | -1.5% | -1.87 | +0.2 (616) | -1.8 (606) | -2.0 (620) | -2.9 (379) | -4.6% | 39 | **FAIL** |
| 11:30 | vwap | fade | 2712 | -1.3% | -1.88 | -1.0 (754) | -1.8 (756) | -2.2 (753) | +0.6 (449) | -3.1% | 39 | **FAIL** |
| 11:30 | session_move | fade | 2692 | -1.5% | -2.17 | +0.1 (734) | -1.9 (756) | -1.7 (753) | -3.1 (449) | -4.2% | 39 | **FAIL** |
| 10:30 | vwap | fade | 2712 | -1.7% | -2.39 | -1.5 (754) | -0.8 (756) | -2.6 (753) | -2.0 (449) | -1.4% | 41 | **FAIL** |
| 10:30 | session_move | fade | 2691 | -1.7% | -2.45 | -0.3 (733) | -0.6 (756) | -3.5 (753) | -2.9 (449) | -2.2% | 41 | **FAIL** |
| 10:30 | trail30 | fade | 2689 | -2.1% | -3.01 | -2.3 (731) | -1.8 (756) | -2.4 (753) | -2.0 (449) | -1.2% | 41 | **FAIL** |
| 10:30 | orb15 | fade | 2038 | -2.9% | -3.19 | -0.4 (548) | -2.6 (588) | -4.9 (561) | -3.8 (341) | -3.5% | 40 | **FAIL** |

### Slices

**gap_behaviour (follow) at 10:00** — slice noise floor t = 2.26

| Slice | Days | Excess in slice | Elsewhere | t (difference) | Verdict |
|---|---|---|---|---|---|
| Mon | 294 | +5.0% | +2.5% | +1.03 | holds |
| Tue | 314 | +3.5% | +2.8% | +0.26 | holds |
| Wed | 298 | +0.8% | +3.5% | -1.05 | holds |
| Thu | 315 | +3.7% | +2.8% | +0.39 | holds |
| Fri | 338 | +1.8% | +3.3% | -0.55 | holds |
| fomc | 38 | +5.0% | +2.9% | +0.35 | holds |
| cpi | 84 | +4.2% | +2.9% | +0.31 | holds |
| jobs | 92 | -0.4% | +3.2% | -0.79 | weaker, not significant |
| opex | 72 | +5.9% | +2.8% | +0.57 | holds |
| quad_witching | 22 | +2.2% | +3.0% | -0.09 | too few days |
| month_end | 70 | +2.7% | +3.0% | -0.07 | holds |
| quarter_end | 23 | +0.6% | +3.0% | -0.31 | too few days |
| after_megacap_earnings | 134 | +8.0% | +2.5% | +1.55 | holds |

**orb15 (follow) at 10:30** — slice noise floor t = 2.26

| Slice | Days | Excess in slice | Elsewhere | t (difference) | Verdict |
|---|---|---|---|---|---|
| Mon | 379 | +4.6% | +2.5% | +0.97 | holds |
| Tue | 430 | +2.7% | +2.9% | -0.11 | holds |
| Wed | 421 | +2.2% | +3.0% | -0.36 | holds |
| Thu | 413 | -0.0% | +3.6% | -1.61 | weaker, not significant |
| Fri | 395 | +5.1% | +2.3% | +1.21 | holds |
| fomc | 62 | -6.4% | +3.1% | -1.92 | weaker, not significant |
| cpi | 99 | +6.8% | +2.7% | +0.99 | holds |
| jobs | 91 | +7.7% | +2.7% | +1.11 | holds |
| opex | 92 | +10.2% | +2.5% | +1.93 | holds |
| quad_witching | 29 | +17.6% | +2.6% | +2.23 | too few days |
| month_end | 91 | -0.6% | +3.0% | -0.78 | weaker, not significant |
| quarter_end | 26 | +6.6% | +2.8% | +0.49 | too few days |
| after_megacap_earnings | 142 | +1.6% | +2.9% | -0.35 | holds |

**trail30 (follow) at 10:30** — slice noise floor t = 2.26

| Slice | Days | Excess in slice | Elsewhere | t (difference) | Verdict |
|---|---|---|---|---|---|
| Mon | 502 | +0.8% | +2.5% | -0.97 | holds |
| Tue | 554 | +3.0% | +1.9% | +0.58 | holds |
| Wed | 551 | +2.7% | +2.0% | +0.37 | holds |
| Thu | 543 | +1.4% | +2.3% | -0.54 | holds |
| Fri | 539 | +2.9% | +2.0% | +0.49 | holds |
| fomc | 87 | +2.5% | +2.1% | +0.11 | holds |
| cpi | 128 | +3.6% | +2.1% | +0.46 | holds |
| jobs | 127 | +6.3% | +1.9% | +1.25 | holds |
| opex | 129 | +2.9% | +2.1% | +0.25 | holds |
| quad_witching | 43 | +9.0% | +2.0% | +1.22 | holds |
| month_end | 129 | +1.0% | +2.2% | -0.36 | holds |
| quarter_end | 43 | +3.4% | +2.1% | +0.26 | holds |
| after_megacap_earnings | 185 | +2.1% | +2.2% | -0.04 | holds |

### Blind trade by slice (descriptive only — net level not trustworthy)

| Slice | 10:30 | 11:30 | 13:00 | 14:00 |
|---|---|---|---|---|
| all | -0.8% (5412) | -3.7% (5412) | -6.0% (5412) | -5.4% (5412) |
| Mon | -2.4% (1011) | -5.5% (1011) | -9.0% (1011) | -8.8% (1011) |
| Tue | -0.0% (1115) | -3.6% (1115) | -6.4% (1115) | -5.9% (1115) |
| Wed | -0.8% (1110) | -4.5% (1110) | -5.8% (1110) | -0.3% (1110) |
| Thu | -0.0% (1092) | -2.3% (1092) | -3.3% (1092) | -5.1% (1092) |
| Fri | -0.7% (1084) | -3.0% (1084) | -5.7% (1084) | -7.1% (1084) |
| fomc | -3.6% (175) | -4.3% (175) | -6.7% (175) | +25.9% (175) |
| cpi | +1.0% (258) | -3.1% (258) | -8.6% (258) | -3.8% (258) |
| jobs | +0.4% (258) | -3.1% (258) | -2.5% (258) | -5.5% (258) |
| opex | -3.3% (260) | -3.8% (260) | -3.6% (260) | -8.0% (260) |
| quad_witching | -2.0% (86) | -1.4% (86) | -0.0% (86) | -7.3% (86) |
| month_end | +1.0% (259) | -3.6% (259) | -6.0% (259) | -6.1% (259) |
| quarter_end | -3.4% (86) | -5.5% (86) | -9.2% (86) | -8.1% (86) |
| after_megacap_earnings | +0.8% (379) | -1.5% (379) | -4.0% (379) | -2.4% (379) |

---

# Share-price check — 2026-10-21

Is the morning edge real direction, or something the option model manufactures? The four
forward-tested morning signals (follow side) were scored on the **share itself**, exiting
where the ATM option would have hit +50% / −35% (levels fixed at entry), else at 15:30, with a
1 bp round-trip cost. Pre-registered in `analytics/share_lab.py` before the run; 4 tests, noise
floor t = 1.67. Tool: `python research.py shares`.

## Verdict

**The direction is real, and it is tiny.** All four signals beat a coin flip on the share in
every period (2016–18, 2019–21, 2022–24, 2025–now), with no option pricing involved:

| Signal | Time | Excess per trade | t | Net since 2022 | Verdict |
|---|---|---|---|---|---|
| `orb15` | 10:30 | +1.77 bp | +3.52 | +1.32 bp | **PASS** |
| `trail30` | 10:30 | +0.93 bp | +2.30 | +0.02 bp | **PASS** |
| `orb15` | 10:00 | +1.44 bp | +2.27 | +0.95 bp | **PASS** |
| `gap_behaviour` | 10:00 | +1.59 bp | +2.71 | −0.27 bp | INCONCLUSIVE (net slightly negative since 2022) |

- The option results were not a model artefact: the same signals carry the same sign and
  similar strength with the share alone.
- The edge lives in the first stretch after entry. Holding the share to 15:30 instead is noisy
  and mostly fails (descriptive table below), consistent with the intraday study's finding
  that nothing passes from 11:30 on.
- It is too small to trade as shares: about a basis point a trade after costs. In option
  terms, one basis point of SPY is roughly 3% of an ATM 0DTE option's premium (delta 0.5,
  $1.23 premium), the same order as the option round-trip cost (~2.5% of premium) — so
  whether options capture it net is still the open question the real-quote replay answers.

## Full tables

Morning signals on the share (follow side; 1 bp round-trip cost; noise floor t = 1.67)

Pre-registered: exit where the ATM option would hit +50% / -35% (static levels at entry), else 15:30.

| Signal | Time | Days | Excess bps/trade | t | 2016-2018 | 2019-2021 | 2022-2024 | 2025-now | Net since 2022 (bps) | Verdict |
|---|---|---|---|---|---|---|---|---|---|---|
| gap_behaviour | 10:00 | 1559 | +1.59 | +2.71 | +2.06 (431) | +2.57 (438) | +0.90 (438) | +0.28 (252) | -0.27 | **INCONCLUSIVE** |
| orb15 | 10:00 | 1587 | +1.44 | +2.27 | +0.59 (438) | +1.89 (435) | +1.71 (428) | +1.63 (286) | +0.95 | **PASS** |
| trail30 | 10:30 | 2689 | +0.93 | +2.30 | +1.10 (731) | +0.83 (756) | +0.89 (753) | +0.89 (449) | +0.02 | **PASS** |
| orb15 | 10:30 | 2038 | +1.77 | +3.52 | +0.48 (548) | +2.30 (588) | +2.41 (561) | +1.89 (341) | +1.32 | **PASS** |

Descriptive only: plain hold to 15:30.

| Signal | Time | Days | Excess bps/trade | t | 2016-2018 | 2019-2021 | 2022-2024 | 2025-now | Net since 2022 (bps) | Verdict |
|---|---|---|---|---|---|---|---|---|---|---|
| gap_behaviour | 10:00 | 1559 | +2.70 | +1.37 | +3.88 (431) | +1.09 (438) | +4.76 (438) | -0.07 (252) | +1.99 | **FAIL** |
| orb15 | 10:00 | 1587 | +2.92 | +1.47 | +0.32 (438) | +2.46 (435) | +6.67 (428) | +1.98 (286) | +3.79 | **INCONCLUSIVE** |
| trail30 | 10:30 | 2689 | -0.63 | -0.46 | -2.18 (731) | -1.81 (756) | +4.87 (753) | -5.33 (449) | +0.06 | **FAIL** |
| orb15 | 10:30 | 2038 | +2.39 | +1.47 | -2.73 (548) | +1.43 (588) | +9.51 (561) | +0.53 (341) | +5.11 | **FAIL** |

---

# Confirmed morning - 2026-10-29

Claude's tactic, built from what held up: the morning continuation is the only
direction edge, 10:30 is its steadiest time, and the edge is about the size of
costs, so the aim is fewer, better trades. Rule: at 10:30 trade only when
trail30 and orb15 (the two 10:30 passes) are both non-zero and agree; follow
them. ATM option, the autopilot's exits, costs - the intraday study's label.

Pre-registered before the run (scratch script, rule and bar written first):
this is about the 60th test on the same 2016-2026 data, so the bar was the
strictest yet - pooled t >= sqrt(2 ln 60) = 2.86, positive in all four
periods, net positive since 2022 - AND more excess per trade than trail30
alone, or the filter adds nothing.

**Verdict: PASS.** +3.1% of premium a trade over the coin flip (t 3.29), on
1,790 days; positive in every period; net +3.2% since 2022. Per trade it beats
trail30 alone (+2.1%) and, narrowly, orb15 alone (+2.8%) - the confirmation
mostly keeps orb15's days and drops the ones where the trend disagrees.

Caveats, plainly: it combines two signals that already passed on this data, so
the in-sample result flatters it however strict the floor; it is still the
same "morning move continues" bet; and the simulator's absolute level is
untrustworthy (excess over the coin flip is the measure). It goes into the lab
as `morning_confirmed_1030` and trades its own $10,000 as `agent_claude` - kept
OUT of the morning family and the switch rule - and earns its place forward.

Confirmed morning (pre-registered 2026-10-29), floor t = 2.86

| Signal | Side | Days | Excess/trade | t | 2016-2018 | 2019-2021 | 2022-2024 | 2025-now | Net since 2022 | Win % | Verdict |
|---|---|---|---|---|---|---|---|---|---|---|---|
| confirmed | follow | 1790 | +3.1% | +3.29 | +1.3 (465) | +2.8 (520) | +4.8 (512) | +3.7 (293) | +3.2% | 46 | **PASS** |
| trail30 | follow | 2689 | +2.1% | +2.95 | +2.5 (731) | +1.6 (756) | +2.3 (753) | +2.0 (449) | +0.8% | 44 | **PASS** |
| orb15 | follow | 2038 | +2.8% | +3.09 | +0.7 (548) | +2.2 (588) | +4.9 (561) | +3.6 (341) | +3.1% | 46 | **PASS** |

---

# Premarket - 2026-10-29

SPY/QQQ options only trade 09:30-16:00, so the premarket (04:00-09:30) is
information, not a trading window. Ten years of premarket minute bars
(Alpaca, `python research.py fetch --premarket`) against three tests
pre-registered in `analytics/premarket_lab.py` and committed before the run.
Tool: `python research.py premarket`.

## Verdict

**Direction: nothing.** Neither the late-premarket drift (08:00-09:29) nor the
premarket high/low break says which way the option will pay at 10:00 (t -0.62
and +0.97, both FAIL). The drift agrees with the gap's direction 63% of the
time - most of what it knows, the gap already carries.

**Volatility: a strong yes.** After a WIDE premarket (range at least 1.5x its
own 20-day normal) the share moves 1.34x what the option's volatility implies
between 10:00 and 15:30; after a QUIET one (2/3 of normal or less), 0.96x.
t +7.58, the strongest result in this whole study, and the gap holds in every
period (2016-18 1.31 vs 0.96, 2019-21 1.22 vs 0.81, 2022-24 1.50 vs 1.15,
2025-now 1.32 vs 0.96). Wide days have moved more than implied since 2022
(1.43x). PASS.

What that means and doesn't:
- The "implied move" here is the simulator's (k x VIX at the open, k fixed per
  ticker). Real 0DTE option prices may already rise on wide-premarket days -
  only real quotes can say how much of the 1.34x a buyer actually gets.
- It forecasts SIZE, not direction: a quiet premarket marks the days a bought
  option is most likely to bleed. The simulated 10:00 straddle (with the
  autopilot's exits, net of costs) loses -6.4% of premium on quiet days, -1.1%
  on wide days, -4.1% on all days.
- Natural next uses, each to be pre-registered and tested before it trades:
  skip buying on quiet-premarket days (every buying agent); a straddle only on
  wide days; and, once real quotes exist, premium selling on quiet days.

Premarket tests (pre-registered 2026-10-29; noise floor t = 1.48)

Direction at 10:00 (option label, follow side, net of costs):

| Signal | Side | Days | Excess/trade | t | 2016-2018 | 2019-2021 | 2022-2024 | 2025-now | Net since 2022 | Win % | Verdict |
|---|---|---|---|---|---|---|---|---|---|---|---|
| pre_drift | follow | 2692 | -0.5% | -0.62 | +0.2 (734) | -1.0 (756) | -0.3 (753) | -0.8 (449) | +0.2% | 43 | **FAIL** |
| pre_levels | follow | 1454 | +1.1% | +0.97 | -0.3 (472) | +3.0 (390) | +0.2 (372) | +1.9 (220) | +0.7% | 45 | **FAIL** |

Volatility: |move 10:00-15:30| / implied move, WIDE premarket (ratio >= 1.5) vs QUIET (<= 1/1.5), one value per day:

| Test | Days wide / quiet | Wide | Quiet | t | 2016-2018 | 2019-2021 | 2022-2024 | 2025-now | Wide since 2022 | Verdict |
|---|---|---|---|---|---|---|---|---|---|---|
| pre_range | 766 / 806 | 1.34 | 0.96 | +7.58 | 1.31 / 0.96 | 1.22 / 0.81 | 1.50 / 1.15 | 1.32 / 0.96 | 1.43 | **PASS** |

Descriptive only:

- 10:00 straddle (simulated, call + put, net of costs, % of premium per leg): wide -1.1% (766 days), quiet -6.4% (806 days), all -4.1% (2691 days)
- pre_drift agrees with gap_direction on 63% of 5294 days, gap_behaviour on 51% of 2632 days

---

# Quiet-premarket filter - 2026-10-29

The premarket study found a quiet premarket marks a day that moves less than
the option price expects. Question: should the buying agents stand aside on
those days? Rule: no bought option at 10:30 on a ticker whose premarket range
was QUIET (at most 2/3 of its own 20-day normal; known by 09:30).

Pre-registered before the run (scratch script, rule and bar written first),
on the intraday study's 10:30 label (ATM, the autopilot's exits, costs), one
value per day. About the 61st test on this data, so floor t = 2.87. PASS
needed all four: (1) the blind bought option (coin flip) does better on the
REST of the days than on QUIET ones, t >= 2.87; (2) in all four periods;
(3) QUIET days lose since 2022; (4) the morning tactic (trail30, agent_morning's
rule) earns more per trade since 2022 with the filter than without.

**Verdict: PASS**, all four. The coin flip loses -8.3% a trade on quiet days
vs -5.5% on the rest (t +3.96), worse in every period, -3.1% on quiet days
since 2022. trail30 since 2022: +0.7% a trade unfiltered, +1.8% filtered,
skipping 22% of trades. Always-call improves the most (quiet days -5.3%).

The exception: on the confirmed-morning rule the skipped days were
*profitable* since 2022 (+1.5%), so the filter would have cost agent_claude
money lately - it is not applied there.

Caveats: the "implied" move is the simulator's (k x VIX), and real 0DTE
prices may already be cheaper on quiet mornings, which would shrink the
effect - only forward trades on real quotes can say. Forward test: agent_calm
= agent_morning's rule plus the filter, read against agent_morning (same
signal, same days, minus the quiet ones). The live ratio is computed from the
same Alpaca bars by the same code (signals/premarket.py; it reproduced the
research value exactly on a spot check), and every lab entry now logs its
`premarket_ratio`, so `research.py labstats` splits all lab buys by class.

Quiet-premarket filter (pre-registered 2026-10-29), floor t = 2.87

Primary: the blind bought option at 10:30 (coin flip, net of costs), one value per day

| Days rest / quiet | Rest | Quiet | t | 2016-2018 | 2019-2021 | 2022-2024 | 2025-now | Quiet since 2022 | trail30 net/trade since 2022: all -> kept | Verdict |
|---|---|---|---|---|---|---|---|---|---|---|
| 2306 / 806 | -5.5% | -8.3% | +3.96 | -11.9% / -17.0% | -6.2% / -7.9% | -1.0% / -2.4% | -1.5% / -4.1% | -3.1% | +0.7% -> +1.8% | **PASS** |

Checks: t >= floor yes, every period yes, quiet loses since 2022 yes, helps trail30 yes

Descriptive: each agent rule, net per trade (% of premium), all 2016-2026 and since 2022

| Rule | Trades | Skipped | All | Kept | Skipped days | Since 2022: all | kept | skipped | Total P&L change from skipping |
|---|---|---|---|---|---|---|---|---|---|
| Morning 10:30 (trail30) | 5333 | 22% | -3.7% | -2.5% | -8.0% | +0.7% | +1.8% | -3.3% | +9430 pts (+1618 since 2022) |
| Confirmed morning | 2872 | 21% | -2.4% | -1.8% | -4.8% | +2.5% | +2.7% | +1.5% | +2927 pts (-384 since 2022) |
| Coin flip | 5370 | 22% | -5.9% | -5.2% | -8.2% | -1.3% | -0.9% | -3.1% | +9753 pts (+1535 since 2022) |
| Always call | 5370 | 22% | -5.6% | -4.7% | -8.8% | -1.3% | -0.3% | -5.3% | +10450 pts (+2657 since 2022) |

---

# Real-price replay - 2026-12-06

The first test on **real option prices** instead of the Black-Scholes label: every
SPY/QQQ 0DTE trade priced from Alpaca's minute bars (the VWAP of real trades),
plus half the measured bid-ask spread on every leg and $2.10 of fees per leg.
710 sessions, 2024-02-01 to 2026-12-04. Twelve tests pre-registered in
`docs/superpowers/specs/2026-12-06-real-price-replay-design.md`, committed before
any option price was fetched (noise floor t = 2.23). Tool: `python research.py
realprice` (`analytics/option_replay.py`, `data/option_history.py`).

## Verdict

**Nothing passes. Every strategy loses money after real costs, including selling
premium.**

- **Direction (5 tests): the morning signals beat the coin by about the simulated
  amount, but not by enough to cover costs.** Excess over the coin is +2.3% to
  +3.3% a trade on the three 10:30 signals, positive in 2024 and 2025 and fading
  in 2026. The best t is 2.04 (`orb15`@10:30), below the 2.23 floor. Net per
  trade is -0.4% (`orb15`@10:30), -0.7% (`confirmed`), -1.1% (`trail30`, the
  only INCONCLUSIVE: positive excess in every year, t 1.72). The 10:00 signals
  FAIL outright. The coin-flip trade itself loses -3.4% a trade (t -5.8), and the
  edge doesn't make that up.
- **Exits (3 tests): today's exits are as good as anything tested.** Holding to
  15:30 or getting out at 11:30 makes no measurable difference. **Dropping the
  stops (target only) is reliably WORSE: -6.9% a trade, t -4.06, worse in every
  year.** The stops and the trailing stop earn their keep.
- **Selling (4 tests): no premium to collect at 10:30 at retail costs.** Iron
  butterfly -2.2% of maximum risk a trade (held) and -2.3% (managed), iron condor
  -4.3% (t -3.18, negative every year), credit spread in the trail30 direction
  -1.0%. Even before spreads (h = 0) they are slightly negative, so the fees
  (2.9-3.8% of maximum risk for four legs) are what sink them. Worst days lose
  more than the whole maximum risk once spread and fees are added (-156%), and
  the deepest drawdowns are $9-13k at one lot per ticker.
- **Robustness:** at three times the measured spreads every result gets worse by
  1-4 points; at zero spread the best direction test is +0.1%. Nothing is close
  enough to the line that the spread estimate decides it.

## What it means

- The morning effect is **real in direction and too small to harvest** with a
  bought 0DTE option at retail costs: about 2-3% of premium a trade against
  about 3.4% of costs and decay for the coin flip. This is the outcome the plan
  wrote down in advance for "everything fails".
- **The autopilot switch stays off.** `autopilot_promotion` can still read as met
  on the live sample, but this replay says the candidate loses money on real
  prices over 710 days.
- **No selling agent.** The case for one rested on the variance premium; at
  10:30-15:30 with four legs of fees it isn't there.

## Two data findings

1. **The research share-bar cache is dividend-adjusted** (Alpaca
   `adjustment: all`): in 2024 SPY sits about $15 below the price that traded
   (QQQ about $6). The first run picked option strikes from it, so SPY 2024 came
   out "unusable" on 219 of 231 days. That run was discarded. Strikes now come
   from raw bars (`history/raw/`); signals stay on the adjusted series, as in
   all earlier research. Nothing in the tests or rules changed. Earlier
   simulated results are unaffected: the Black-Scholes label is consistent
   with whatever series it is given.
2. **The lab's own fills run about 6-7 points a trade worse than real trades.**
   Across 232 lab trades since 2026-10-20, the lab paid a median 4.2% above the
   real traded price at entry and sold about 2.3 points below it at exit (the
   cross-check table: same direction, correlation 0.5-0.9, the lab always
   worse). The lab therefore understates every strategy by roughly the same
   amount: comparisons against the coin are still fair, absolute P&L is too
   pessimistic. **Measured in full later the same day**
   (`docs/superpowers/specs/2026-12-06-fill-gap-design.md`, `research.py
   fillgap`): across 1,001 lab trades, the mean gap is -6.35 points a trade
   (90% CI over days -9.3 to -3.8). The delay correction does carry the old
   quote's falling implied volatility forward (the corrected mid is +2.9% too
   rich before noon, and -16% to -34% too cheap after 15:30). But that error
   hits entry and exit alike, so it cancels in a trade's return. A pre-registered
   time-of-day IV fix removed the level error yet left the trade gap at -6.0.
   The gap comes from false stops: the lab's held prices swing more than real
   ones, so its -35% stop fires on trades that really lost 10-30%.

## Simulator check

The Black-Scholes label tracks real trades well (correlation 0.76-0.80, exit
class agrees 77-80%) but is 1-3 points a trade too kind (trail30 side: +0.3%
simulated vs -1.1% real). The 2016-2026 excess-over-coin results stand. Their
absolute levels should be read about 1.5 points lower.

## Full tables
Window: 2024-02-01 .. 2026-12-04. Half-spreads h ($): {"SPY": {"1000": 0.005, "1030": 0.005, "exit": 0.005}, "QQQ": {"1000": 0.01, "1030": 0.01, "exit": 0.005}}. Fees $2.10 a leg, round trip.

Coverage (unusable / complete sessions):

| Ticker | Year | Unusable | Sessions | Kept |
|---|---|---|---|---|
| QQQ | 2024 | 3 | 231 | yes |
| QQQ | 2025 | 1 | 250 | yes |
| QQQ | 2026 | 3 | 233 | yes |
| SPY | 2024 | 3 | 231 | yes |
| SPY | 2025 | 0 | 250 | yes |
| SPY | 2026 | 1 | 233 | yes |

Days with at least one usable ticker: 710 (the plan needs 400).

### A. Direction on real prices (5 tests, noise floor t = 2.23)

| Test | Days | Excess/trade | t | 2024 | 2025 | 2026 | Net/trade | Net at 3h | Net at h=0 | Win % | Verdict |
|---|---|---|---|---|---|---|---|---|---|---|---|
| gap_behaviour@10:00 | 405 | -0.0% | -0.01 | +7.6 (129) | -1.1 (132) | -5.9 (144) | -2.6% | -4.8% | -2.7% | 43 | **FAIL** |
| orb15@10:00 | 440 | +2.3% | +1.23 | +9.5 (133) | +0.6 (161) | -2.5 (146) | -1.4% | -3.7% | -1.0% | 45 | **FAIL** |
| trail30@10:30 | 710 | +2.3% | +1.72 | +3.6 (228) | +2.9 (250) | +0.4 (232) | -1.1% | -2.4% | -0.6% | 44 | **INCONCLUSIVE** |
| orb15@10:30 | 547 | +3.3% | +2.04 | +5.8 (179) | +5.7 (186) | -1.5 (182) | -0.4% | -1.7% | +0.1% | 45 | **FAIL** |
| confirmed@10:30 | 475 | +3.1% | +1.75 | +5.1 (159) | +5.0 (164) | -1.2 (152) | -0.7% | -2.0% | -0.3% | 45 | **FAIL** |

### B. Exits on trail30@10:30, each vs today's exits (3 tests, floor t = 2.23)

| Exit set | Days | Net difference/trade | t | 2024 | 2025 | 2026 | Verdict |
|---|---|---|---|---|---|---|---|
| E1 hold to 15:30 | 703 | -3.0% | -0.66 | -4.9 (225) | +1.1 (247) | -5.3 (231) | **NO DIFFERENCE SHOWN** |
| E2 out at 11:30 | 703 | -0.3% | -0.68 | -0.5 (225) | -1.7 (247) | +1.3 (231) | **NO DIFFERENCE SHOWN** |
| E3 target only | 703 | -6.9% | -4.06 | -6.4 (225) | -7.1 (247) | -7.2 (231) | **WORSE** |

Descriptive: the coin-flip trade at 10:30 under each exit set (net per trade):

| Exit set | Days | Net/trade | t |
|---|---|---|---|
| E0 today | 710 | -3.4% | -5.81 |
| E1 hold to 15:30 | 703 | -5.5% | -2.04 |
| E2 out at 11:30 | 710 | -3.3% | -6.73 |
| E3 target only | 703 | -9.5% | -9.07 |

### C. Selling premium at 10:30 (4 tests, floor t = 2.23); return on maximum risk

| Test | Days | Net/trade | t | 2024 | 2025 | 2026 | Net at 3h | Net at h=0 | Win % | Worst day | Worst 5% | $ / day (1 lot each) | Deepest drawdown $ | Verdict |
|---|---|---|---|---|---|---|---|---|---|---|---|---|---|---|
| C1 iron butterfly, held | 698 | -2.2% | -1.30 | -0.0 (223) | -5.0 (246) | -1.3 (229) | -5.4% | -0.4% | 57 | -156.3% | -105.6% | -8.68 | -9,318 | **FAIL** |
| C2 iron butterfly, managed | 707 | -2.3% | -1.33 | -0.9 (227) | -3.8 (250) | -2.0 (230) | -5.8% | -0.6% | 57 | -156.3% | -102.2% | -14.33 | -12,675 | **FAIL** |
| C3 iron condor, held | 697 | -4.3% | -3.18 | -3.7 (224) | -5.8 (245) | -3.2 (228) | -8.3% | -2.0% | 64 | -177.8% | -101.2% | -13.93 | -10,649 | **FAIL** |
| C4 credit spread with trail30, held | 702 | -1.0% | -0.75 | +1.4 (224) | -2.7 (247) | -1.5 (231) | -2.1% | -0.4% | 64 | -111.8% | -95.9% | -8.03 | -13,048 | **FAIL** |
| C4 coin flip (both sides averaged) | 698 | -0.6% | -1.10 | -0.0 (223) | -1.3 (246) | -0.4 (229) | -1.7% | -0.0% | 57 | -43.2% | -32.9% | -4.34 | -4,659 | **descriptive** |

### Descriptive

Controls (today's exits, net per trade):

| Trade | Days | Net/trade | t |
|---|---|---|---|
| always call 10:00 | 710 | -4.2% | -2.78 |
| always put 10:00 | 710 | -1.8% | -1.17 |
| coin flip 10:00 | 710 | -3.0% | -5.38 |
| always call 10:30 | 710 | -3.1% | -2.07 |
| always put 10:30 | 710 | -3.6% | -2.27 |
| coin flip 10:30 | 710 | -3.4% | -5.81 |

Costs per trade (spread = net at h=0 minus net at h; fees as % of premium or risk):

| Trade | Spread cost | Fees |
|---|---|---|
| ATM single 10:00 | 0.2% | 1.4% |
| ATM single 10:30 | 0.7% | 1.6% |
| C1 iron butterfly, held | 1.8% | 2.9% |
| C2 iron butterfly, managed | 1.6% | 2.9% |
| C3 iron condor, held | 2.3% | 3.8% |

Per ticker (net per trade, today's exits; days):

| Test | SPY | QQQ |
|---|---|---|
| gap_behaviour@10:00 | -4.4% (362) | +0.3% (345) |
| orb15@10:00 | -1.7% (352) | -0.2% (353) |
| trail30@10:30 | +0.4% (708) | -2.6% (704) |
| orb15@10:30 | -0.6% (459) | -0.9% (456) |
| confirmed@10:30 | -0.5% (402) | -1.2% (390) |
| C1 iron butterfly, held | -2.2% (659) | -1.7% (676) |
| C2 iron butterfly, managed | -3.8% (679) | -0.3% (687) |
| C3 iron condor, held | -3.4% (655) | -3.7% (672) |
| C4 credit spread with trail30, held | -1.4% (686) | -0.6% (691) |

Simulator check (the Black-Scholes label vs real prices, same ticker-days):

| Trade (10:30, E0) | Ticker-days | Simulated mean | Real mean | Correlation | Exit class agrees |
|---|---|---|---|---|---|
| call | 1417 | +0.2% | -3.0% | +0.76 | 77% |
| put | 1417 | -2.6% | -3.6% | +0.79 | 80% |
| trail30 side | 1412 | +0.3% | -1.1% | +0.80 | 79% |

Lab cross-check (the lab's honest-fill trades vs the replay, same ticker, day, side):

| Lab strategy | Trades matched | Lab mean | Replay mean | Correlation |
|---|---|---|---|---|
| morning_confirmed_1030 | 27 | -8.8% | +7.0% | +0.51 |
| morning_gap | 38 | -22.5% | -16.7% | +0.92 |
| morning_orb | 33 | -8.2% | -2.7% | +0.94 |
| morning_orb_1030 | 36 | -5.7% | +5.1% | +0.60 |
| morning_trail_1030 | 64 | -0.8% | +2.7% | +0.73 |
| null_call | 66 | -21.4% | -8.6% | +0.69 |
| null_coin | 66 | -12.9% | -8.0% | +0.87 |
| null_put | 66 | +0.2% | +8.6% | +0.81 |

Days after 2026-12-04: none in this run (the window ends there; later days will be reported separately as 'since the plan').


# Selling 0DTE options on the 200 EMA - 2026-12-10

A strategy from a Reddit post, tested on **real option prices** at the owner's
request: after each 1-minute close, if QQQ is above its 200-period EMA be short
the at-the-money 0DTE put, if below be short the ATM call; flip on every cross,
flat at 15:50. Rules, costs and the pass rule were committed before any option
price was fetched (`docs/superpowers/specs/2026-12-10-ema-short-0dte-design.md`).
Tool: `python research.py emashort` (`analytics/ema_short.py`). 702-704 sessions
per ticker, 2024-02-16 to 2026-12-09, one contract, Alpaca 1-minute trade
prices, the measured half-spread and $2.10 of fees per position.

## Verdict

**FAIL on both tickers, reliably: about -$60 a day on QQQ (t -5.5) and -$46 on
SPY (t -5.9), negative in every year.**

- **Before costs it earns nothing:** about -$2 a day gross on both tickers. The
  premium collected and the losses on reversals cancel out.
- **Costs decide it:** about 14 positions a day (90th percentile 28), each
  paying $2.10 of fees and the spread. On QQQ that is roughly $55-60 a day, the
  whole loss. Even with a zero spread it loses about $31 a day.
- **The EMA side adds nothing:** the same flips with the side drawn by a coin
  lose about as much (QQQ -$75, SPY -$38 a day).
- **Tails:** worst day -$3,820 (QQQ) on one contract, the worst 5% of days
  average -$800, deepest drawdown -$44,465. About -0.6% of the margin a day.
- **Why it looked good on Reddit:** only 5 of 35 months were positive on QQQ
  (4 of 35 on SPY). November 2026, the poster's "few weeks", was one of the
  best: +$1,140 on QQQ and +$1,550 on SPY. A trending month makes few crosses;
  most months chop.

Nothing goes to the lab. The question is closed.

## Full tables

Window: 2024-02-16 .. 2026-12-09. Half-spread h: QQQ $0.01, SPY $0.005. Fees $2.10 a position (round trip). One contract. Pass: t >= 2.23, every year > 0.

Coverage:

| Ticker | Year | Unusable | Sessions | Kept |
|---|---|---|---|---|
| SPY | 2024 | 0 | 220 | yes |
| SPY | 2025 | 1 | 250 | yes |
| SPY | 2026 | 0 | 235 | yes |
| QQQ | 2024 | 0 | 220 | yes |
| QQQ | 2025 | 2 | 250 | yes |
| QQQ | 2026 | 1 | 235 | yes |

## Results ($ per day, one contract, net of spread and fees)

| Ticker | Days | $/day | t | 2024 | 2025 | 2026 | $/day at 3h | $/day at h=0 | Verdict |
|---|---|---|---|---|---|---|---|---|---|
| SPY | 704 | -45.65 | -5.93 | -44.74 (220) | -64.85 (249) | -26.15 (235) | -74.16 | -31.39 | **FAIL (reliably loses)** |
| QQQ | 702 | -59.97 | -5.54 | -63.85 (220) | -87.19 (248) | -27.48 (234) | -116.62 | -31.65 | **FAIL (reliably loses)** |

## Descriptive

| Ticker | Winning days | Positions/day (median / 90th) | Worst day | Worst 5% of days (mean) | Deepest drawdown | Return on margin/day | Random side $/day (t) | Skipped entries | Earlier-bar buy-backs |
|---|---|---|---|---|---|---|---|---|---|
| SPY | 45% | 13 / 28 | -2,097 | -592 | -34,169 | -0.376% | -37.63 (-3.68) | 7 | 6 |
| QQQ | 47% | 12 / 28 | -3,820 | -800 | -44,465 | -0.568% | -75.20 (-5.75) | 7 | 9 |

---

# Morning 10:30, strong or agreed mornings only - 2026-12-22

Does `trail30@10:30` pay if it sits out weak moves, or mornings when SPY and QQQ
point opposite ways? Rules and pass mark were committed first
(`docs/superpowers/specs/2026-12-22-strong-morning-design.md`); tool:
`python research.py strongmorning`. Same real option prices, window and costs as
the 2026-12-06 replay, and its unfiltered row reproduces that result exactly.

## Verdict

**All three filters: NO.** None makes money after costs, so none gets an agent and
"filter trail30 by its size or by agreement" is closed.

- **Strong moves only** (at least the ticker's median move) drops half the trades
  and nets -0.3% a trade against -1.1%, but the trades it skips did no worse than
  the ones it keeps (t +0.05). The size of the move carries no information.
- **SPY and QQQ agree** is the best of the three: net -0.5%, excess +2.9% (t 1.84),
  positive every year. The skipped mornings did worse (-4.1%), but there are few of
  them and the gap is within noise (t +1.31).
- **Both together** is no better than either.
- 2026 is weak whatever the filter (+0.2% to +1.4% over the coin). The fade seen on
  2026-12-06 isn't caused by weak or split mornings.

## Full tables

Real option prices, 2024-02-01 .. 2026-12-04, 710 usable days; floor t = 2.38. trail30 is today's rule.

| Rule | Days | Trades | Excess/trade | t | 2024 | 2025 | 2026 | Net/trade | Net at 3h | Net at h=0 | Win % | 2016-2023 simulated excess (t, days) | Verdict |
|---|---|---|---|---|---|---|---|---|---|---|---|---|---|
| trail30 | 710 | 1412 | +2.3% | +1.72 | +3.6 (228) | +2.9 (250) | +0.4 (232) | -1.1% | -2.4% | -0.6% | 44 | +1.9% (+2.35, 1988) | **today's rule** |
| V1 strong | 432 | 728 | +3.0% | +1.61 | +5.5 (143) | +3.4 (143) | +0.2 (146) | -0.3% | -1.9% | -0.2% | 44 | +2.3% (+1.98, 1218) | **NO** |
| V2 agree | 602 | 1201 | +2.9% | +1.84 | +3.9 (193) | +3.3 (209) | +1.4 (200) | -0.5% | -1.9% | -0.1% | 45 | +2.2% (+2.32, 1654) | **NO** |
| V3 both | 413 | 708 | +2.8% | +1.47 | +5.1 (136) | +2.9 (136) | +0.5 (141) | -0.7% | -2.1% | -0.5% | 44 | +1.3% (+1.04, 1140) | **NO** |

Descriptive: the trades each filter keeps against the ones it skips (net per trade).

| Rule | Kept | Skipped | Difference t | Kept, SPY | Kept, QQQ |
|---|---|---|---|---|---|
| V1 strong | -0.3% | -0.5% | +0.05 | -0.7% (359) | -1.2% (369) |
| V2 agree | -0.5% | -4.1% | +1.31 | +0.4% (602) | -1.2% (599) |
| V3 both | -0.7% | -0.1% | -0.20 | -1.3% (347) | -1.0% (361) |

---

# A 10:30 model that sees the wider market - 2026-12-22

Can the 10:30 bot pick better with breadth, chips, bonds, the dollar and high-yield
credit beside SPY's and QQQ's own moves? Rules committed before the data was
downloaded (`docs/superpowers/specs/2026-12-22-learned-morning-design.md`), the
fitted model committed before the exam (`analytics/learned_morning_model.json`).
Tool: `python research.py learnedmorning fetch|train|exam`.

## Verdict

**NO. The model never expects to cover its costs, so it never trades, and no agent
is added.**

- **It was to trade only when it expected at least 3.4% over a coin**, what a 10:30
  coin flip really loses. In training that happened on 6 held-out days in eight
  years; in the exam on none of 710 (largest prediction 3.38, median 1.01). The
  penalty shrinks predictions, so this bar is strict, but it was fixed beforehand.
- **The wider market adds nothing.** Trading every day (descriptive), the full model
  beats the coin by +3.4% and the same model with only SPY's and QQQ's own moves by
  +3.3%. In the 2016-2023 held-out years neither beat plain trail30 (+1.6% and
  +1.5% against +1.9%).
- **Blending the ticker's own three signals gets to break-even, not past it**: net
  -0.0% a trade against trail30's -1.1%, excess +3.3% (t 2.53). It isn't a pass:
  it is a descriptive row picked out after the fact, two of its inputs were chosen
  on data that includes these years, and 2026 is negative (-0.6%).
- Predicting the 10:30 direction is closed, as the spec says. What is left is the
  cost side (Task 1 of the decision-quality plan).

## Training (2016-2023, simulated label)

3,969 ticker-days, penalty 1. Squared error 1767.39 against 1770.48 for predicting
nothing: the inputs explain about 0.2% of what a trade does.

| Input | trail30 | orb15 | session_move | breadth | equal_weight | chips | bonds | dollar | credit |
|---|---|---|---|---|---|---|---|---|---|
| Weight | +0.71 | +0.41 | +0.38 | +0.09 | -0.57 | +0.09 | +0.47 | -0.00 | +0.73 |

| Held-out years 2016-2023 | Excess/trade | t | Days |
|---|---|---|---|
| trail30 (today's rule) | +1.9% | +2.36 | 1987 |
| Model, confident days | +15.9% | +0.98 | 6 |
| Model, every day | +1.6% | +1.86 | 1990 |
| Own inputs only, every day | +1.5% | +1.81 | 1989 |

## Exam

Real option prices, 2024-02-01 .. 2026-12-04, 710 usable days; floor t = 2.40. Confident = |prediction| >= 3.4; over 1417 ticker-days the largest was 3.38, the median 1.01.

| Rule | Days | Trades | Excess/trade | t | 2024 | 2025 | 2026 | Net/trade | Net at 3h | Net at h=0 | SPY net | QQQ net | Verdict |
|---|---|---|---|---|---|---|---|---|---|---|---|---|---|
| trail30 (today's rule) | 710 | 1412 | +2.3% | +1.72 | +3.6 (228) | +2.9 (250) | +0.4 (232) | -1.1% | -2.4% | -0.6% | +0.4% | -2.6% | **descriptive** |
| Model, confident days | 0 | 0 | - | - | - (0) | - (0) | - (0) | - | - | - | - | - | **NO** |
| Model, every day | 710 | 1417 | +3.4% | +2.50 | +5.2 (228) | +5.9 (250) | -1.1 (232) | +0.0% | -1.5% | +0.5% | +1.0% | -0.8% | **descriptive** |
| Own inputs only, every day | 710 | 1417 | +3.3% | +2.53 | +5.8 (228) | +4.7 (250) | -0.6 (232) | -0.0% | -1.5% | +0.4% | +1.1% | -1.0% | **descriptive** |

---

# All-day trend bot on SPY and QQQ shares - 2026-12-22

Does following a move that leaves the day's normal range pay on the share itself,
checked every half hour? Rules committed before anything was computed
(`docs/superpowers/specs/2026-12-22-all-day-shares-design.md`). Tool:
`python research.py alldayshares`.

## Verdict

**PROMISING: positive after costs over 11 years and since the rule was published,
but short of a PASS (t 1.97 against 2.0, and -0.05 bp a day at the stress cost).**

- **The direction is real before costs**: +3.86 bp a day, t 4.53, positive in all
  four periods. It is the strongest gross result in this file.
- **Costs take more than half of it.** At $10,000 a position (1.25 bp a side) +1.69
  bp a day is left; at $5,000 (2.25 bp) nothing is.
- **Since publication it is weaker**: +0.92 bp a day, t 0.51. That is positive, and
  also what luck alone could easily give.
- **It is QQQ, not SPY**: QQQ +3.11 bp (t 2.98), SPY +0.31 (t 0.39). Dropping SPY
  now would be picking the winner after the fact, so the verdict keeps both.
- **It lives on a few big days.** Summed, the net is +46% over 11 years, 22 points
  of it from 2018; without the ten best days it is +13%. Three of eleven years lost.
- **Not a replacement for holding the shares**: +4.1% a year against +17.2%, with a
  deepest fall of 12% against 31%. Its case is smaller falls and profits both ways.
- **More checks make it worse**: every 5 minutes doubles the trades, lowers the
  gross and loses money net (-1.76 bp a day).

Checked by a second implementation in pandas that shares no code with
`analytics/all_day_shares.py`: same 2,732 days, means and t-stats to two decimals.

**Correction, 2026-12-23: half days were counted as full days.** Shares keep trading
after a 13:00 close, so the complete-session check (300 bars, one of them late) let
about 20 early-close days through. With them cut at 13:00 and left out (2,711 days):
net +1.59 bp a day (t 1.85), after publication +0.75 (t 0.41), at 2.25 bp a side
-0.16. The verdict stays PROMISING. The tables below are the original run. The same
check is used by the other studies here, which therefore include two or three such
days a year; they haven't been rerun. The paper bot sits half days out.

## Full tables

SPY and QQQ shares, 2016-01-25 .. 2026-12-04, 2732 days (645 after publication). bp of the position a day, net of 1.25 bp a side unless noted; t in brackets.

**Verdict: PROMISING**

| Cost a side | Whole window | After publication |
|---|---|---|
| 0.0 bp | +3.86 (+4.53) | +3.09 (+1.71) |
| 0.6 bp | +2.81 (+3.30) | +2.05 (+1.14) |
| 1.25 bp | +1.69 (+1.97) | +0.92 (+0.51) |
| 2.25 bp | -0.05 (-0.06) | -0.81 (-0.45) |

| Descriptive | Whole window | 2016-2018 | 2019-2021 | 2022-2024 | 2025-now |
|---|---|---|---|---|---|
| Bot, SPY + QQQ, net | +1.69 (+1.97) | +1.89 (+1.23) | +0.68 (+0.43) | +3.25 (+1.95) | +0.51 (+0.23) |
| Bot, before costs | +3.86 (+4.53) | +4.12 (+2.68) | +2.70 (+1.71) | +5.51 (+3.32) | +2.70 (+1.21) |
| Bot, SPY, net | +0.31 (+0.39) | +0.03 (+0.02) | -0.11 (-0.07) | +2.20 (+1.38) | -1.55 (-0.83) |
| Bot, QQQ, net | +3.11 (+2.98) | +3.91 (+2.11) | +1.48 (+0.77) | +4.30 (+2.15) | +2.56 (+0.91) |
| Long side, net | +0.98 (+1.84) | +0.52 (+0.57) | +0.81 (+0.92) | +2.39 (+2.16) | -0.22 (-0.14) |
| Short side, net | +0.70 (+1.05) | +1.37 (+1.09) | -0.12 (-0.09) | +0.86 (+0.68) | +0.73 (+0.45) |
| Checking every 5 minutes, net | -1.76 (-1.93) | -1.03 (-0.68) | -3.90 (-2.24) | +0.35 (+0.20) | -2.81 (-1.13) |
| Checking every 5 minutes, before costs | +2.70 (+3.00) | +3.54 (+2.34) | +0.33 (+0.19) | +5.01 (+2.91) | +1.49 (+0.60) |
| Buy the open, sell the close (no costs) | +2.44 (+1.33) | +0.99 (+0.35) | +5.28 (+1.53) | +2.31 (+0.60) | +0.39 (+0.08) |

| Trades | A day per ticker | Days with none | Win rate | Average win | Average loss |
|---|---|---|---|---|---|
| Every 30 minutes | 0.87 | 41% | 37% | +0.46% | -0.24% |
| Every 5 minutes | 1.78 | 33% | 22% | +0.43% | -0.14% |

| $10,000, compounded | A year | Volatility a year | Sharpe | Deepest fall | Worst day |
|---|---|---|---|---|---|
| Bot, net | +4.1% | 7.1% | +0.60 | -12.1% | -5.7% |
| Bot after publication, net | +2.1% | 7.3% | +0.32 | -12.1% | -1.4% |
| Buy and hold | +17.2% | 19.8% | +0.90 | -30.9% | -12.1% |
| Buy and hold after publication | +16.4% | 19.1% | +0.89 | -20.7% | -6.0% |

Net by year, summed (%): 2016 -5.9, 2017 -2.5, 2018 +22.4, 2019 -2.2, 2020 +1.6,
2021 +5.7, 2022 +11.0, 2023 +8.7, 2024 +4.7, 2025 +0.3, 2026 +2.1.

# Day type, two Reddit setups and move size - 2026-12-31

Question: can we tell a trending day from a choppy one in time, do an 8 EMA pullback
(trend days) and a VWAP rejection (choppy days) make money on same-day SPY/QQQ options,
and is a forecast of the day's range worth anything? Rules fixed and committed before
any result: `docs/superpowers/specs/2026-12-31-day-type-design.md`. Code:
`analytics/day_type_prep.py`, `analytics/day_type.py`. Shares 2016 .. 2026-12-09, real
option prices 2024-02-16 .. 2026-12-09.

## Verdict

- **Trend or chop: NO at 09:30, 10:00 and 10:30.** AUC 0.52 (0.50 is a coin), and worse
  probabilities than always quoting the average rate. About 35% of days trend; the third
  rated likeliest to trend did so 36-38% of the time.
- **Size of the day: USEFUL.** AUC 0.76-0.77. But option prices already know it: our
  forecast alone is no better than the straddle's (worse at 09:35). Adding it to the
  straddle cuts the error by about 1% (passes at 10:00 only, t 2.84).
- **The setups: 11 of 12 versions NO, none PASSES.** Unfiltered, all six lose after costs.
  The poster's whole playbook with our estimate: -2.3% (ride) to -3.7% (2R) a trade.
- **One lead, not proof**: the 10-minute EMA pullback, held until a bar closes across the
  EMA, only when the estimate leans trend: +2.5% a trade net (t 0.65), +6.7% over the coin
  (t 2.28; PASS needed 3.06). Checked after the fact: without its best 5 of 344 days it
  loses 3.0% a trade, and at three times the spread it loses. In share prices the kept
  trades beat the skipped ones in 2018-20, 2021-23 and 2024-26. It is the best of 12 tests,
  sitting on an estimate that barely predicts the day type.
- **Sizing by the forecast (0.7 size, stop -50% on wild days): NO.** On 1,390 replayed
  Morning 10:30 trades at the same average size the deepest drawdown grew from 31.0 to 38.7
  premiums, because of the wider stop; smaller size alone made no difference (30.6). Trades
  on wild days were not more volatile in % of premium (sd 44 against 46): the option
  price already scales with the expected move. The bots' own trades are too few.

Descriptive: the app's dealer-gamma label did not separate trend days either (34% on
negative, 39% on positive gamma; 53 and 44 days since July).

## Full tables

### Estimates

| Moment | Outcome | Days | Base rate | AUC | t | 2018-20 | 2021-23 | 2024-26 | Brier vs base | Bottom third | Top third | Verdict |
|---|---|---|---|---|---|---|---|---|---|---|---|
| 09:30 | trend | 2229 | 36.7% | 0.519 | +1.71 | 0.514 | 0.535 | 0.533 | -0.28% | 34.3% | 38.2% | NO |
| 10:00 | trend | 2229 | 35.0% | 0.517 | +1.56 | 0.522 | 0.526 | 0.519 | -1.13% | 33.1% | 35.5% | NO |
| 10:30 | trend | 2229 | 35.4% | 0.524 | +2.15 | 0.530 | 0.504 | 0.543 | -0.97% | 32.6% | 36.5% | NO |
| 09:30 | size | 2229 | 49.0% | 0.761 | +29.26 | 0.786 | 0.750 | 0.745 | +20.92% | 24.3% | 76.4% | USEFUL |
| 10:00 | size | 2229 | 49.5% | 0.770 | +30.34 | 0.802 | 0.733 | 0.768 | +22.36% | 23.6% | 77.2% | USEFUL |
| 10:30 | size | 2229 | 49.0% | 0.773 | +30.67 | 0.794 | 0.749 | 0.774 | +22.95% | 23.6% | 78.6% | USEFUL |

Same as yesterday:
- 09:30: after a trend day 33.3% trend, after a choppy day 38.7%. Right with a yes/no call at 50%: 62.9%; always saying chop: 63.3%.
- 10:00: after a trend day 31.9% trend, after a choppy day 36.8%. Right with a yes/no call at 50%: 64.2%; always saying chop: 65.0%.
- 10:30: after a trend day 31.9% trend, after a choppy day 37.4%. Right with a yes/no call at 50%: 63.8%; always saying chop: 64.6%.

Dealer gamma just before 10:00, against the rest of the day:
- negative: 85 ticker-days, 53 days, trend 34.1%, range 1.40x normal
- neutral: 32 ticker-days, 24 days, trend 15.6%, range 1.06x normal
- positive: 69 ticker-days, 44 days, trend 39.1%, range 1.18x normal

### Money tests (% of premium, real option prices)

| Setup | Exit | Days used | Trades | Traded days | Net a trade | t | Excess over coin | t | 2024 | 2025 | 2026 | Net, 3x spread | Net, no spread | Wins | Verdict |
|---|---|---|---|---|---|---|---|---|---|---|---|---|---|---|---|
| EMA5 | 2R | all | 2240 | 673 | -5.82% | -4.91 | -0.30% | -0.28 | +1.82 | +0.35 | -2.94 | -8.55% | -4.42% | 36% | **NO** |
| EMA5 | 2R | filtered | 1179 | 416 | -3.38% | -1.96 | +1.85% | +1.22 | +5.24 | +0.63 | +0.14 | -6.11% | -1.98% | 39% | **NO** |
| EMA5 | ride | all | 2079 | 673 | -2.25% | -1.14 | +1.68% | +1.20 | +4.78 | +0.90 | -0.39 | -5.05% | -0.81% | 23% | **NO** |
| EMA5 | ride | filtered | 1080 | 415 | -2.10% | -0.82 | +2.03% | +1.10 | +5.00 | -0.57 | +2.18 | -4.84% | -0.68% | 24% | **NO** |
| EMA10 | 2R | all | 1251 | 589 | -6.43% | -2.95 | -0.06% | -0.03 | -1.09 | +1.91 | -1.14 | -9.30% | -4.94% | 35% | **NO** |
| EMA10 | 2R | filtered | 675 | 344 | -0.47% | -0.14 | +4.52% | +1.71 | +1.60 | +8.91 | +2.56 | -3.33% | +1.01% | 39% | **NO** |
| EMA10 | ride | all | 1167 | 588 | -5.35% | -2.13 | +0.72% | +0.37 | +2.41 | -2.81 | +2.80 | -8.21% | -3.88% | 24% | **NO** |
| EMA10 | ride | filtered | 615 | 344 | +2.53% | +0.65 | +6.65% | +2.28 | +6.58 | +6.02 | +7.36 | -0.34% | +4.01% | 27% | **PROMISING** |
| VWAP | 2R | all | 1191 | 541 | -5.26% | -3.41 | -1.01% | -0.72 | +3.18 | -0.15 | -6.20 | -7.80% | -3.96% | 35% | **NO** |
| VWAP | 2R | filtered | 594 | 302 | -4.33% | -2.03 | +0.48% | +0.26 | +8.82 | -0.66 | -7.14 | -6.98% | -2.98% | 34% | **NO** |
| VWAP | ride | all | 1102 | 541 | -0.62% | -0.19 | +2.57% | +1.10 | +4.01 | +6.33 | -3.08 | -3.19% | +0.70% | 16% | **NO** |
| VWAP | ride | filtered | 548 | 301 | +0.49% | +0.11 | +4.52% | +1.44 | +5.42 | +7.12 | +0.71 | -2.18% | +1.86% | 17% | **NO** |

Entries skipped for lack of an option print: 29.

### Does the estimate help?

| Setup | Exit | Kept | Skipped | Difference | t | Helps? |
|---|---|---|---|---|---|---|
| EMA5 | 2R | -3.38% | -7.88% | +4.50 | +1.92 | no |
| EMA5 | ride | -2.10% | -3.70% | +1.61 | +0.46 | no |
| EMA10 | 2R | -0.47% | -12.01% | +11.54 | +2.84 | YES |
| EMA10 | ride | +2.53% | -11.80% | +14.34 | +3.08 | YES |
| VWAP | 2R | -4.33% | -6.92% | +2.58 | +0.88 | no |
| VWAP | ride | +0.49% | -3.71% | +4.20 | +0.70 | no |

### If the day type were known in advance (not tradable)

| Setup | Exit | Net on days that really matched | On the others |
|---|---|---|---|
| EMA5 | 2R | +2.82% | -9.71% |
| EMA5 | ride | +9.93% | -7.59% |
| EMA10 | 2R | +8.70% | -13.78% |
| EMA10 | ride | +14.50% | -14.70% |
| VWAP | 2R | -8.74% | +3.60% |
| VWAP | ride | -16.74% | +41.73% |

### The same trades in share price, before costs

| Setup | Exit | 2016-26 bp a trade | t | 2024-26 | Matching estimate 2018-26 | t | Other days | Matching day type, known afterwards | Other |
|---|---|---|---|---|---|---|---|---|---|
| EMA5 | 2R | -0.57 | -2.03 | -0.19 | -0.06 | -0.14 | -0.81 | +3.27 | -2.68 |
| EMA5 | ride | +0.67 | +1.66 | +1.30 | +0.88 | +1.32 | +0.32 | +4.46 | -1.36 |
| EMA10 | 2R | -0.20 | -0.43 | +0.85 | +0.84 | +1.08 | -1.17 | +5.41 | -3.37 |
| EMA10 | ride | +0.70 | +1.33 | +0.59 | +2.34 | +2.66 | -0.78 | +8.00 | -3.64 |
| VWAP | 2R | -0.74 | -1.98 | -0.47 | -0.73 | -1.31 | -1.27 | -2.46 | +2.34 |
| VWAP | ride | +1.53 | +2.44 | +0.59 | +1.31 | +1.31 | +1.67 | -3.65 | +13.72 |

### The whole playbook (EMA5 on trend-likely, VWAP on chop-likely)

- 2R: 1773 trades on 623 days, net -3.68% a trade (t -2.75), excess +1.28% (t +1.08)
- ride: 1628 trades on 620 days, net -2.28% a trade (t -1.03), excess +2.43% (t +1.51)

### Range forecasts

Error = root mean squared error of the log range; r = correlation with the real range.

| Moment | Days | Error: options | Ours | Both | Ours vs options t | Verdict | Both vs options t | Verdict |
|---|---|---|---|---|---|---|---|---|
| 09:35 | 446 | 0.368 (r 0.76) | 0.391 (r 0.72) | 0.367 (r 0.76) | -3.18 (-0.0165, -0.0193) | WORSE | +1.38 (+0.0021, +0.0006) | no difference shown |
| 10:00 | 445 | 0.380 (r 0.76) | 0.389 (r 0.74) | 0.375 (r 0.76) | -1.27 (-0.0087, -0.0064) | no difference shown | +2.84 (+0.0032, +0.0036) | BETTER |
| 10:30 | 447 | 0.392 (r 0.75) | 0.410 (r 0.73) | 0.388 (r 0.76) | -2.16 (-0.0143, -0.0145) | no difference shown | +2.18 (+0.0034, +0.0024) | no difference shown |

Buying the straddle, sold 15:30, after costs:

| Moment | All days | Forecast most above options (third) | t | Range that day vs options' forecast |
|---|---|---|---|---|
| 09:35 | -1.47% | +4.87% | +0.82 | 1.08x |
| 10:00 | -3.61% | +9.64% | +1.43 | 1.12x |
| 10:30 | -3.58% | +8.75% | +1.19 | 1.10x |

### Sizing

Morning 10:30 rule: 1390 trades on 697 days, 315 of them on wild days. Mean return, wild days -0.30% (sd 44.2), others -1.26% (sd 45.6).

| Version (same average size) | Mean a trade | Deepest drawdown (in full-size premiums) | Smaller drawdown in resamples | Verdict |
|---|---|---|---|---|
| Today | -1.04% | 31.0 | - | - |
| Smaller and wider stop (main test) | -1.50% | 38.7 | 7% | NO |
| Smaller only | -1.10% | 30.6 | 35% | - |
| Wider stop only | -1.57% | 42.0 | 7% | - |

The bots' own closed trades, smaller on wild days, same average size:

| Bot | Trades | First | On wild days | Today: mean, drawdown | Sized: mean, drawdown | Enough? |
|---|---|---|---|---|---|---|
| Autopilot | 36 of 44 | 2026-09-23 | 5 | +4.37%, 1.7 | +4.97%, 1.7 | too few |
| Morning 10:30 | 94 of 98 | 2026-10-21 | 31 | +1.29%, 4.8 | +1.80%, 4.5 | yes |
| Morning, skips quiet premarkets | 61 of 63 | 2026-10-30 | 27 | -2.98%, 5.4 | -3.42%, 5.5 | too few |
