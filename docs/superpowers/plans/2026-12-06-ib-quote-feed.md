# IBKR Quote Feed Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** A separate process records IBKR bid/ask for SPY, QQQ and TQQQ options about once a minute in market hours, without placing orders or touching the worker.

**Architecture:** Pure helpers and a thin IB adapter live in `data/ib_quotes.py`. `ib_feed.py` is the loop that owns the connection, the polling and the heartbeat. Storage goes in `storage/db.py`, like every other table. A scheduled task (`0DTE-IBFeed`) runs the loop.

**Tech Stack:** Python 3.13, `ib_async` 3.x (IB Gateway socket API), sqlite3, pytest.

**Spec:** `docs/superpowers/specs/2026-12-06-ib-quote-feed-design.md`

## Global Constraints

- No order code anywhere in the feed: no `placeOrder`, `cancelOrder`, `reqGlobalCancel` or `Order(`. Connect with `readonly=True`.
- Default connection: 127.0.0.1:4001, `client_id` 31. Market data type 3.
- Tickers `[SPY, QQQ, TQQQ]`, `strikes_each_side: 2`, `poll_seconds: 60`, `enabled: true`.
- Single-instance lock port 47635 (47632 worker, 47633 feeds, 47634 agents).
- Logs go to `<data dir>/logs/ib_feed.log` (data dir = the database's folder), never AppData.
- No change to worker.py's behaviour, the lab's pricing or the agents.

## Review Focus

1. Gateway not running or logged out at start → the process stays up, logs the outage once and retries with backoff (30 s doubling to 300 s). Tested in Task 3 (`test_connect_failure_backs_off_and_logs_once`).
2. Gateway drops mid-session → the next cycle sees `isConnected()` false and reconnects. Tested in Task 3 (`test_reconnects_after_drop`).
3. Quote fields arrive as NaN or -1 (no quote, after hours) → stored as NULL, never as NaN or -1. Tested in Task 1 (`test_num_cleans_nan_and_minus_one`).
4. TQQQ on a Tuesday (no same-day expiry) → the nearest later expiry is used. Tested in Task 1 (`test_pick_expiration_falls_forward`).
5. One ticker's chain or quote request fails → the other tickers are still recorded in that cycle. Tested in Task 3 (`test_one_ticker_failing_does_not_stop_others`).

---

### Task 1: Pure helpers and the IB adapter (`data/ib_quotes.py`)

**Files:**
- Create: `data/ib_quotes.py`
- Test: `tests/test_ib_quotes.py`
- Modify: `requirements.txt` (add `ib_async>=3.0   # IBKR quotes via IB Gateway (ib_feed.py)`)

**Interfaces:**
- Produces:
  - `pick_expiration(expirations: Iterable[str], today: date) -> str | None` (YYYYMMDD strings; today's if listed, else the nearest later one, else None)
  - `pick_strikes(strikes: Iterable[float], spot: float, each_side: int) -> list[float]` (sorted ascending; the strike nearest spot, plus `each_side` either side where they exist)
  - `contracts_to_quote(ticker: str, expiration: str, strikes: list[float], held_rows) -> list[tuple[str, float, str]]` → sorted, de-duplicated `(option_type, strike, expiration_yyyymmdd)` for call and put at each strike, plus held rows for this ticker. Held rows are mappings with `ticker`, `option_type`, `strike`, `expiration` (ISO `YYYY-MM-DD`), converted to YYYYMMDD.
  - `data_type_label(code: int | None) -> str | None`: {1: "live", 2: "frozen", 3: "delayed", 4: "delayed_frozen"}
  - `num(value) -> float | None`: None for None, NaN, inf or values ≤ 0 used as a placeholder (-1)
  - `class IBQuoteSource(ib, host: str, port: int, client_id: int)` with `connect() -> None` (readonly, timeout 10, `fetchFields=StartupFetch(0)`, then `reqMarketDataType(3)`), `is_connected() -> bool`, `disconnect() -> None`, `chain(ticker: str, today: date) -> tuple[list[str], list[float]]` (from `reqSecDefOptParams`, the SMART row whose tradingClass equals the ticker; cached per ticker per day), `spot(ticker: str) -> float | None` (`reqTickers(Stock(ticker, "SMART", "USD"))`, `marketPrice()`), `quotes(ticker: str, contracts: list[tuple[str, float, str]]) -> list[dict]` (qualify the `Option`s, `reqTickers`, one dict a contract with keys `option_type, strike, expiration (ISO), bid, ask, bid_size, ask_size, last, data_type`; contracts that don't qualify are skipped).

- [ ] **Step 1: Write the failing tests**

```python
def test_pick_expiration_today():
    assert pick_expiration(["20261207", "20261209"], date(2026, 12, 7)) == "20261207"
def test_pick_expiration_falls_forward():           # TQQQ on a Tuesday
    assert pick_expiration(["20261207", "20261209"], date(2026, 12, 8)) == "20261209"
def test_pick_expiration_none_left():
    assert pick_expiration(["20261204"], date(2026, 12, 8)) is None
def test_pick_strikes_centres_on_spot():
    assert pick_strikes([645, 646, 647, 648, 649, 650, 651], 647.69, 2) == [646, 647, 648, 649, 650]
def test_pick_strikes_half_dollar_grid_and_edges():
    assert pick_strikes([47, 47.5, 48, 48.5], 47.72, 2) == [47, 47.5, 48, 48.5]
def test_contracts_merge_held_and_dedupe():
    held = [{"ticker": "QQQ", "option_type": "put", "strike": 648.0, "expiration": "2026-12-07"},
            {"ticker": "QQQ", "option_type": "call", "strike": 660.0, "expiration": "2026-12-09"},
            {"ticker": "SPY", "option_type": "call", "strike": 700.0, "expiration": "2026-12-07"}]
    out = contracts_to_quote("QQQ", "20261207", [648.0], held)
    assert out == [("call", 648.0, "20261207"), ("call", 660.0, "20261209"), ("put", 648.0, "20261207")]
def test_num_cleans_nan_and_minus_one():
    assert num(float("nan")) is None and num(-1) is None and num(None) is None and num(2.5) == 2.5
def test_data_type_label():
    assert [data_type_label(c) for c in (1, 2, 3, 4, None)] == ["live", "frozen", "delayed", "delayed_frozen", None]
def test_quotes_builds_rows_from_fake_ib():   # FakeIB returns tickers with NaN bid, live type
    ...  # asserts the row keys above, ISO expiration, bid None, data_type "live"
def test_connect_is_read_only():               # FakeIB records connect kwargs
    ...  # asserts readonly=True, port 4001, clientId 31, and reqMarketDataType(3) called
def test_no_order_api_in_feed_code():
    for path in ("data/ib_quotes.py", "ib_feed.py"):
        text = Path(path).read_text(encoding="utf-8")
        assert not re.search(r"placeOrder|cancelOrder|reqGlobalCancel|\bOrder\(", text)
```

(`test_no_order_api_in_feed_code` skips `ib_feed.py` until Task 3 creates it.)

- [ ] **Step 2: Run them, expect FAIL (module missing).** `python -m pytest tests/test_ib_quotes.py -q`
- [ ] **Step 3: Implement `data/ib_quotes.py`.** Import `ib_async` lazily inside `IBQuoteSource` methods, so the pure helpers and tests load without it.
- [ ] **Step 4: Run them, expect PASS.**
- [ ] **Step 5: Commit** `IB feed: quote helpers and a read-only IB adapter`

### Task 2: Storage (`storage/db.py`)

**Files:**
- Modify: `storage/db.py` (schema + helpers next to the held-quote ones)
- Test: `tests/test_ib_feed.py` (storage part)

**Interfaces:**
- Produces:
  - Table `ib_quote_snapshots(id, ticker, timestamp, option_type, strike, expiration, bid, ask, bid_size, ask_size, last, spot, data_type, minutes_since_open)` + index `(ticker, timestamp DESC)`
  - Table `ib_feed_heartbeat(id=1, pid, updated_at, connected INTEGER, data_type, note)`
  - `insert_ib_quote_snapshots(db_path, ticker: str, rows: list[dict], timestamp: str | None = None) -> int`
  - `get_ib_quote_snapshots(db_path, ticker: str | None = None, since: str | None = None) -> list[sqlite3.Row]`
  - `set_ib_feed_heartbeat(db_path, pid: int, connected: bool, data_type: str | None, note: str) -> None`
  - `get_ib_feed_heartbeat(db_path) -> sqlite3.Row | None`

- [ ] **Step 1: Failing tests:** `test_ib_quote_rows_round_trip` (two rows under one timestamp, read back oldest-first, NULLs preserved, filter by ticker) and `test_heartbeat_is_one_row` (two sets → one row, latest values).
- [ ] **Step 2: Run, expect FAIL.**
- [ ] **Step 3: Implement** (same pattern as `insert_held_quote_snapshots`).
- [ ] **Step 4: Run, expect PASS.**
- [ ] **Step 5: Commit** `IB feed: ib_quote_snapshots and heartbeat tables`

### Task 3: The loop (`ib_feed.py`) and settings

**Files:**
- Create: `ib_feed.py`
- Modify: `config/settings.yaml` (an `ib_feed:` block with the Global Constraints values and a comment)
- Test: `tests/test_ib_feed.py`

**Interfaces:**
- Consumes: Task 1's `IBQuoteSource`, `pick_expiration`, `pick_strikes`, `contracts_to_quote`; Task 2's storage helpers; `worker.is_market_open`, `worker.minutes_since_market_open`; `storage.get_open_shadow_positions`.
- Produces:
  - `poll_once(source, config: dict, db_path: str, now: datetime) -> dict` → `{"rows": int, "data_type": str | None, "errors": list[str]}`; per ticker: chain → expiration → spot → strikes → contracts (+held) → quotes → insert with `spot` and `minutes_since_open`. Exceptions per ticker are caught and listed in `errors`.
  - `class Connector(source, log, sleep=time.sleep)` with `ensure() -> bool`: connects when not connected; on failure it waits `backoff` (30 s doubling to 300 s, reset on success) and logs only the first failure of an outage plus the recovery.
  - `main()` with `--once` (one poll now, even outside market hours, then exit): settings, `check_database_location`, `init_db`, lock 47635, file logging, loop every `poll_seconds`, heartbeat every cycle (`connected`, latest `data_type`, note like `"rows 30, delayed"` / `"market closed"` / `"gateway down"`). Re-reads settings each cycle; `enabled: false` idles.

- [ ] **Step 1: Failing tests** with a `FakeSource`:
  - `test_poll_records_atm_and_held_contracts` (2 strikes each side → 10 rows + 1 held contract = 11 rows for QQQ; spot and minutes_since_open stored)
  - `test_one_ticker_failing_does_not_stop_others` (SPY chain raises → QQQ rows still written, error lists SPY)
  - `test_connect_failure_backs_off_and_logs_once` (3 failures → sleeps 30, 60, 120; one "down" log line)
  - `test_reconnects_after_drop` (connected, then `is_connected` False → connect called again; recovery logged)
  - `test_settings_block_defaults` (load_settings()["ib_feed"] has the Global Constraints values)
- [ ] **Step 2: Run, expect FAIL.**
- [ ] **Step 3: Implement `ib_feed.py` and the settings block.**
- [ ] **Step 4: Run the feed tests and the whole suite, expect PASS.**
- [ ] **Step 5: Commit** `IB feed: ib_feed.py loop, settings block`

### Task 4: Scheduled task script and docs

**Files:**
- Create: `register_ib_feed_task.ps1` (registers `0DTE-IBFeed` from XML: LogonTrigger, InteractiveToken, LeastPrivilege, StopExisting, restart 5× every 1 min, no time limit, `python -u ib_feed.py` in the project folder; prints the state)
- Modify: `reregister_tasks.ps1` (add `ib_feed\.py` to both process sweeps so a re-register doesn't leave it orphaned)

- [ ] **Step 1: Run the script, check `Get-ScheduledTask 0DTE-IBFeed` shows Ready/Running.** With the gateway not running yet, the heartbeat note reads "gateway down" and the log shows one outage line.
- [ ] **Step 2: Commit** `IB feed: scheduled task script`
- [ ] **Step 3: Push, open the PR** (body: what it records, the user's gateway steps from the spec, "no orders, no trading change").
