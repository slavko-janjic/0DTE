# Home page and clearer bot pages

Owner-approved 2026-12-24, from a design critique of every page (desktop and phone).

**Why.** The first question every day is "how are my bots doing?". The app opened
on a composite reading that research says has no edge, and the answer was split
between two pages, one of them cut off on a phone.

**What changes**

- **Home** (new, the landing page): the account, what is open now across every
  book, and all bots in one ranked list. Before the open it shows the last
  trading day, never an empty "today". One call: `GET /api/home`.
- **Navigation**: Home, Trades, Bots, Market up front; Signals, Lab, Cost and
  Tuning are research (a sidebar group on desktop, "More" on a phone). Bots has
  three views: Autopilot, Rule bots, AI agents. The old `#autopilot`, `#trades`,
  `#lab`, `#signals` links keep working (push notifications use them).
- **The paper trade form** moves from Signals to Trades.
- **Names**: strategies get plain names (`webapi/names.py`), with the code name
  kept beside them in the Lab. AI agents say "paper", not "live". Every clock is
  New York time and says so.
- **Phone**: tables of bots, strategies and trades become stacked rows instead of
  scrolling sideways. Nothing is explained only on hover.
- **Safety**: changing or resetting the balance asks first; Buy is off while the
  market is closed (it would fill an expired contract at a stale price).
- **Readability**: headers sit over their values; small text meets 4.5:1.

**What does not change**: the look (IBM Plex, cards, colours), any trading rule,
the worker, the database.

**Ranking.** By return since each bot started, with "vs SPY" beside it because the
bots started on different days. The coin flip is in the list, marked as a control.
