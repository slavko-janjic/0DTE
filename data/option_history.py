"""Real SPY/QQQ 0DTE option minute bars from Alpaca, cached on disk, for the
real-price replay (docs/superpowers/specs/2026-12-06-real-price-replay-design.md).

Source: Alpaca's options market-data API on the free plan
(v1beta1/options/bars, timeframe 1Min). It has every trade-based minute bar for
SPY/QQQ options from Feb 2024 to the previous session; no bid/ask history.
Only the contracts the replay needs are fetched - about ten per ticker-day,
listed by analytics.option_replay.contracts_needed from the share bars.

Cache: <data dir>/history/options/{TICKER}_{YEAR}.csv.gz, rows
(day, side, strike, minute, vwap, trades), plus manifest.json listing each
ticker-day already fetched, so a day with no bars is not fetched again. A year
file is rewritten whole via a temp file and rename, never left half-written.
Keys come from data.history.load_keys and are never printed.
"""
import csv
import gzip
import json
import os
import time
from collections import defaultdict
from datetime import date, datetime, time as dtime
from pathlib import Path
from zoneinfo import ZoneInfo

import requests

from analytics import option_replay

OPTION_BARS_URL = "https://data.alpaca.markets/v1beta1/options/bars"
ET = ZoneInfo("America/New_York")
PAUSE = 0.35                # seconds between requests: the free plan allows ~200 a minute


def options_dir(cache: Path) -> Path:
    return Path(cache) / "options"


def _minute(ts: datetime) -> int:
    local = ts.astimezone(ET)
    return local.hour * 60 + local.minute - (9 * 60 + 30)


def parse_symbol(symbol: str) -> tuple[str, float]:
    """SPY240216C00500000 -> ('call', 500.0)."""
    body = symbol[-15:]
    return ("call" if body[6] == "C" else "put"), int(body[7:]) / 1000.0


def fetch_day(ticker: str, day: date, contracts: set, keys: tuple[str, str],
              http=requests, timeout: float = 60.0, pause: float = PAUSE) -> list[tuple]:
    """Regular-hours 1-minute bars for the given (side, strike) contracts
    expiring `day`, following next_page_token. Rows: (side, strike, minute,
    vwap, trades). Retries a 429 a few times; raises on any other HTTP error."""
    headers = {"APCA-API-KEY-ID": keys[0], "APCA-API-SECRET-KEY": keys[1]}
    symbols = sorted(option_replay.occ_symbol(ticker, day, side, strike)
                     for side, strike in contracts)
    start = datetime.combine(day, dtime(9, 30), ET)
    end = datetime.combine(day, dtime(16, 0), ET)
    params = {"symbols": ",".join(symbols), "timeframe": "1Min", "limit": 10000,
              "start": start.isoformat(), "end": end.isoformat()}
    rows = []
    while True:
        for attempt in range(5):
            response = http.get(OPTION_BARS_URL, headers=headers, params=params, timeout=timeout)
            if getattr(response, "status_code", 200) != 429:
                break
            time.sleep(2 ** attempt * pause * 10)
        response.raise_for_status()
        payload = response.json()
        for symbol, bars in (payload.get("bars") or {}).items():
            side, strike = parse_symbol(symbol)
            for bar in bars:
                minute = _minute(datetime.fromisoformat(bar["t"].replace("Z", "+00:00")))
                if 0 <= minute < option_replay.CLOSE and bar.get("vw"):
                    rows.append((side, strike, minute, float(bar["vw"]), int(bar.get("n", 0))))
        token = payload.get("next_page_token")
        if pause:
            time.sleep(pause)
        if not token:
            return rows
        params["page_token"] = token


def year_file(cache: Path, ticker: str, year: int) -> Path:
    return options_dir(cache) / f"{ticker}_{year}.csv.gz"


def manifest_file(cache: Path) -> Path:
    return options_dir(cache) / "manifest.json"


def load_manifest(cache: Path) -> dict:
    path = manifest_file(cache)
    return json.loads(path.read_text(encoding="utf-8")) if path.exists() else {}


def _write_atomic_text(path: Path, text: str) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    temp = path.with_suffix(path.suffix + ".part")
    temp.write_text(text, encoding="utf-8")
    os.replace(temp, path)


def read_year(path: Path) -> list[tuple]:
    """Rows (day, side, strike, minute, vwap, trades)."""
    if not path.exists():
        return []
    with gzip.open(path, "rt", newline="", encoding="utf-8") as fh:
        reader = csv.reader(fh)
        next(reader, None)
        return [(date.fromisoformat(d), s, float(k), int(m), float(v), int(n))
                for d, s, k, m, v, n in reader]


def write_year(path: Path, rows: list[tuple]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    temp = path.with_suffix(path.suffix + ".part")
    with gzip.open(temp, "wt", newline="", encoding="utf-8") as fh:
        writer = csv.writer(fh)
        writer.writerow(["day", "side", "strike", "minute", "vwap", "trades"])
        for d, s, k, m, v, n in rows:
            writer.writerow([d.isoformat(), s, k, m, v, n])
    os.replace(temp, path)


def update_cache(cache: Path, ticker: str, needs: dict, keys: tuple[str, str],
                 http=requests, log=print, pause: float = PAUSE) -> int:
    """Fetches every ticker-day in `needs` ({day: contracts}) not yet in the
    manifest, a year at a time; the year file and manifest are written after
    each year. Returns the number of days fetched."""
    manifest = load_manifest(cache)
    done = set(manifest.get(ticker, []))
    by_year = defaultdict(list)
    for day in sorted(needs):
        if day.isoformat() not in done:
            by_year[day.year].append(day)
    fetched = 0
    for year, days in sorted(by_year.items()):
        path = year_file(cache, ticker, year)
        rows = read_year(path)
        for i, day in enumerate(days, 1):
            rows.extend((day, *row) for row in fetch_day(ticker, day, needs[day], keys,
                                                         http=http, pause=pause))
            done.add(day.isoformat())
            fetched += 1
            if i % 50 == 0:
                log(f"  {ticker} {year}: {i}/{len(days)} days")
        write_year(path, rows)
        manifest[ticker] = sorted(done)
        _write_atomic_text(manifest_file(cache), json.dumps(manifest))
        log(f"  {ticker} {year}: {len(days)} days fetched, {len(rows):,} bars in the year file")
    return fetched


def load_legbars(cache: Path, ticker: str) -> dict:
    """{day: {(side, strike): {minute: vwap}}} for every cached day."""
    out: dict = defaultdict(lambda: defaultdict(dict))
    for path in sorted(options_dir(cache).glob(f"{ticker}_*.csv.gz")):
        for d, s, k, m, v, _ in read_year(path):
            out[d][(s, k)][m] = v
    return out


def fetched_days(cache: Path, ticker: str) -> set:
    return {date.fromisoformat(d) for d in load_manifest(cache).get(ticker, [])}
