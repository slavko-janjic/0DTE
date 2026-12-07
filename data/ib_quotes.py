"""IBKR option quotes through IB Gateway, for the IB quote feed (ib_feed.py,
docs/superpowers/specs/2026-12-06-ib-quote-feed-design.md).

Read-only by design: the connection is opened with readonly=True, and this
module has no order code. The user also ticks "Read-Only API" in the gateway,
so even a bug here can't place a trade.

The pure helpers (expiry and strike choice, the contract list, value
cleaning) need no connection. IBQuoteSource wraps an ib_async.IB instance,
passed in so tests can use a fake; ib_async is imported only when the source
builds contracts.
"""
from __future__ import annotations

import math
from datetime import date
from typing import Iterable

DATA_TYPES = {1: "live", 2: "frozen", 3: "delayed", 4: "delayed_frozen"}
MARKET_DATA_TYPE = 3          # live where subscribed (OPRA), delayed otherwise
CONNECT_TIMEOUT = 10
# ib_async waits forever for a reply by default (RequestTimeout 0). One request
# that never got an answer froze the feed for two hours on 2026-12-07. With a
# timeout the ticker fails for that poll (logged) and the next poll retries.
REQUEST_TIMEOUT = 60
_SIDES = {"call": "C", "put": "P"}
_SIDE_NAMES = {"C": "call", "P": "put"}


def pick_expiration(expirations: Iterable[str], today: date) -> str | None:
    """Today's expiry (YYYYMMDD) when listed, else the nearest later one."""
    key = today.strftime("%Y%m%d")
    later = sorted(e for e in expirations if e >= key)
    return later[0] if later else None


def pick_strikes(strikes: Iterable[float], spot: float, each_side: int) -> list[float]:
    """The listed strike nearest `spot` plus `each_side` strikes either side."""
    ordered = sorted(float(s) for s in strikes)
    if not ordered:
        return []
    centre = min(range(len(ordered)), key=lambda i: (abs(ordered[i] - spot), ordered[i]))
    return ordered[max(0, centre - each_side): centre + each_side + 1]


def contracts_to_quote(ticker: str, expiration: str, strikes: list[float],
                       held_rows) -> list[tuple[str, float, str]]:
    """(option_type, strike, YYYYMMDD) for the call and put at each strike, plus
    every held contract of this ticker (any expiry), sorted and de-duplicated."""
    wanted = {(side, float(k), expiration) for k in strikes for side in ("call", "put")}
    for row in held_rows:
        if row["ticker"] == ticker:
            wanted.add((row["option_type"], float(row["strike"]),
                        str(row["expiration"]).replace("-", "")))
    return sorted(wanted)


def data_type_label(code: int | None) -> str | None:
    return DATA_TYPES.get(code) if code is not None else None


def num(value) -> float | None:
    """A quote field as a float, or None for IB's empty markers (NaN, -1)."""
    if value is None:
        return None
    try:
        value = float(value)
    except (TypeError, ValueError):
        return None
    if not math.isfinite(value) or value < 0:
        return None
    return value


def _iso(yyyymmdd: str) -> str:
    return f"{yyyymmdd[:4]}-{yyyymmdd[4:6]}-{yyyymmdd[6:8]}"


class IBQuoteSource:
    """Read-only quotes from IB Gateway through an ib_async.IB instance."""

    def __init__(self, ib, host: str, port: int, client_id: int):
        self.ib, self.host, self.port, self.client_id = ib, host, port, client_id
        self.ib.RequestTimeout = REQUEST_TIMEOUT
        self._con_ids: dict[str, int] = {}
        self._chains: dict[tuple[str, date], tuple[list[str], list[float]]] = {}

    def connect(self) -> None:
        kwargs = {"host": self.host, "port": self.port, "clientId": self.client_id,
                  "timeout": CONNECT_TIMEOUT, "readonly": True}
        try:
            from ib_async import StartupFetch
            kwargs["fetchFields"] = StartupFetch(0)     # no positions, orders or account data
        except ImportError:
            pass
        self.ib.connect(**kwargs)
        self.ib.reqMarketDataType(MARKET_DATA_TYPE)

    def is_connected(self) -> bool:
        return bool(self.ib.isConnected())

    def disconnect(self) -> None:
        self.ib.disconnect()

    def _stock(self, ticker: str):
        from ib_async import Stock
        return Stock(ticker, "SMART", "USD")

    def _con_id(self, ticker: str) -> int:
        if ticker not in self._con_ids:
            (contract,) = self.ib.qualifyContracts(self._stock(ticker))
            if contract is None or not contract.conId:
                raise LookupError(f"IB doesn't know {ticker}")
            self._con_ids[ticker] = contract.conId
        return self._con_ids[ticker]

    def chain(self, ticker: str, today: date) -> tuple[list[str], list[float]]:
        """(expirations, strikes) of the ticker's own SMART option class,
        cached per ticker per day."""
        key = (ticker, today)
        if key not in self._chains:
            params = self.ib.reqSecDefOptParams(ticker, "", "STK", self._con_id(ticker))
            rows = [p for p in params if p.exchange == "SMART" and p.tradingClass == ticker]
            if not rows:
                raise LookupError(f"no SMART option chain for {ticker}")
            self._chains = {k: v for k, v in self._chains.items() if k[1] == today}
            self._chains[key] = (sorted(rows[0].expirations), sorted(float(s) for s in rows[0].strikes))
        return self._chains[key]

    def spot(self, ticker: str) -> float | None:
        (tick,) = self.ib.reqTickers(self._stock(ticker))
        return num(tick.marketPrice())

    def quotes(self, ticker: str, contracts: list[tuple[str, float, str]]) -> list[dict]:
        """One row per contract IB recognises: bid/ask, sizes, last and whether
        the quote came live or delayed. Contracts IB can't match are skipped."""
        from ib_async import Option
        options = [Option(ticker, expiry, strike, _SIDES[side], "SMART", tradingClass=ticker)
                   for side, strike, expiry in contracts]
        qualified = [c for c in self.ib.qualifyContracts(*options) if c is not None]
        if not qualified:
            return []
        rows = []
        for tick in self.ib.reqTickers(*qualified):
            c = tick.contract
            rows.append({"option_type": _SIDE_NAMES[c.right], "strike": float(c.strike),
                         "expiration": _iso(c.lastTradeDateOrContractMonth),
                         "bid": num(tick.bid), "ask": num(tick.ask),
                         "bid_size": num(tick.bidSize), "ask_size": num(tick.askSize),
                         "last": num(tick.last), "data_type": data_type_label(tick.marketDataType)})
        return rows
