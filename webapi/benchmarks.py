"""What the same money would have made in an index fund since a given day,
for the agents' "vs SPY / vs VWCE" columns.

SPY: S&P 500 ETF, in USD. VWCE: Vanguard FTSE All-World (Xetra, EUR),
converted to USD with EURUSD so it compares like for like with the agents'
dollar books: return_usd = (1 + return_eur) * (1 + eurusd change) - 1.

The base is the last close BEFORE the start day (money invested at that day's
open, roughly); the end is the latest daily close (today's when trading).
Results are cached for 30 minutes so pages stay quick.
"""
from __future__ import annotations

import time
from datetime import date

CACHE_SECONDS = 30 * 60
_cache: dict = {}


def _closes(symbol: str):
    key = ("bars", symbol)
    hit = _cache.get(key)
    if hit and time.monotonic() - hit[0] < CACHE_SECONDS:
        return hit[1]
    from data import market_data
    bars = market_data.get_daily_bars(symbol, period="2y")
    closes = None if bars is None or bars.empty else [(ts.date(), float(c)) for ts, c in bars["Close"].items()]
    _cache[key] = (time.monotonic(), closes)
    return closes


def since_return(symbol: str, since: date, closes=None) -> float | None:
    """% change from the last close before `since` to the latest close."""
    closes = closes if closes is not None else _closes(symbol)
    if not closes:
        return None
    before = [c for d, c in closes if d < since]
    base = before[-1] if before else closes[0][1]
    return (closes[-1][1] / base - 1) * 100 if base else None


def benchmarks(since: date | None) -> dict:
    if since is None:
        return {"spy_pct": None, "vwce_pct": None}
    spy = since_return("SPY", since)
    vwce_eur = since_return("VWCE.DE", since)
    fx = since_return("EURUSD=X", since)
    vwce = ((1 + vwce_eur / 100) * (1 + fx / 100) - 1) * 100 if vwce_eur is not None and fx is not None else None
    return {"spy_pct": round(spy, 2) if spy is not None else None,
            "vwce_pct": round(vwce, 2) if vwce is not None else None}
