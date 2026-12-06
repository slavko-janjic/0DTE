# IBKR quote feed: design

Date: 2026-12-06. Status: approved in conversation ("Looks good", plus "add TQQQ").

## Why

The lab prices option trades from Yahoo chains that run 15 minutes late. The fill-gap
study (#53) found that this lag is the main cause of the lab's losses beyond real
trading: delayed quotes trip stops that real prices would not. The user has opened and
funded an IBKR account. Once the OPRA subscription is active, IBKR sends live
option bid/ask. This feed records those quotes next to Yahoo's, so the delay can be
measured and later removed on evidence rather than guessed.

## Goals

- Record IBKR bid/ask for SPY, QQQ and TQQQ options about once a minute in market
  hours, in a new table, labelled live or delayed per row.
- Keep recording through gateway restarts and logouts, and stay quiet when the
  gateway is down.
- Work before OPRA is active: delayed rows prove the whole path tomorrow.

## Non-goals and anti-goals

- **No orders, ever.** The gateway runs with its Read-Only API setting on, and the feed
  has no order code. A feed that could place a trade has failed, however well it works.
- **No trading change.** The worker, the lab's pricing, the autopilot and the agents are
  untouched. Making the lab price from IBKR quotes is a later, separate decision for the
  user.
- **The user handles all logins.** The app never holds the IBKR password; the user logs
  the gateway in, including the IBKR Mobile confirmation.
- No change to the six LLM agents during the practice week (12-02 to 12-08).

## Approaches

| Approach | Trade-off | Picked |
|---|---|---|
| **A separate process `ib_feed.py`, run as its own scheduled task** | The worker stays exactly as it is, and a gateway outage only stops this feed. Its rows are joined to the lab's by time. | **Yes** |
| Inside the worker loop | One process, but a hung or logged-out gateway could stall the worker that runs the autopilot. ib_async also wants its own event loop, which doesn't fit the worker's synchronous loop. | No |
| The IBKR connector in chat | Already works, but only Claude can call it; the app can't. | No (spot checks only) |

## Design

- **Connection:** `ib_async` (the maintained successor of ib_insync), pinned in
  requirements.txt. Connects to IB Gateway on 127.0.0.1:4001 (live gateway) with a fixed
  client id from settings. Market data type 3: live where subscribed, delayed otherwise.
  If the connection drops or fails, it retries with backoff, logs once per outage, and
  never crashes the process.
- **What it records, about once a minute, while the market is open (the worker's own `is_market_open`: 09:30–16:00 ET, holidays and early closes included):**
  - For each ticker, the expiry: today when one exists (SPY and QQQ daily, TQQQ on
    Mon/Wed/Fri), else the nearest.
  - At-the-money ± 2 strikes, call and put, from the live share price.
  - Every option contract the shadow lab holds (the same open rows the held-quote log
    reads).
- **Table `ib_quote_snapshots`:** timestamp (UTC), ticker, expiration, option_type,
  strike, bid, ask, bid_size, ask_size, last, the underlying price, the data type
  (live / delayed / frozen), and minutes since the open. Indexed on (ticker, timestamp).
  Created in `storage/db.py` like the other tables.
- **Status:** a one-row heartbeat (`ib_feed_heartbeat`: pid, updated_at, connected,
  data type, note) so a glance shows connected / live / delayed / down. Logs go under
  `<data dir>/logs/`, never AppData.
- **Settings:** an `ib_feed:` block in settings.yaml: `enabled`, `host`, `port`,
  `client_id`, `tickers: [SPY, QQQ, TQQQ]`, `strikes_each_side: 2`, `poll_seconds: 60`.
- **Scheduled task `0DTE-IBFeed`:** runs `python -u ib_feed.py` from the project folder
  at logon and restarts on failure, registered by `register_ib_feed_task.ps1`. It runs only
  while the user is logged on, which IB Gateway (a desktop app) needs anyway, so it can be
  registered without an elevated PowerShell. (Builder's call.)
- **Tests (no network):** expiry choice (daily vs Mon/Wed/Fri), strike selection,
  held-contract merging and de-duplication, row building from a fake ticker, the data-type
  label, market-hours gating, and that the feed module never imports or calls an order
  API.

## What the user does

1. Starts IB Gateway (`C:\Jts\ibgateway`) and logs in to the live account.
2. In Configure → Settings → API → Settings: tick **Enable ActiveX and Socket Clients**,
   tick **Read-Only API**, leave the port at 4001, keep **Allow connections from
   localhost only** on, and set the daily auto-restart.
3. Subscribes to OPRA when ready. Until then the rows say "delayed".

## Left to the builder

Streaming subscriptions vs snapshot requests (stay under IBKR's 100-line limit), the
exact retry and backoff timings, and the log format.
