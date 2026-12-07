"""data.ib_quotes: expiry and strike choice, row building, and the read-only IB
adapter. No network: a fake IB object stands in for ib_async.IB."""
import math
import re
from datetime import date
from pathlib import Path
from types import SimpleNamespace

import pytest

from data import ib_quotes as iq

ROOT = Path(__file__).resolve().parents[1]


def test_pick_expiration_today():
    assert iq.pick_expiration(["20261207", "20261209"], date(2026, 12, 7)) == "20261207"


def test_pick_expiration_falls_forward():
    # TQQQ lists Mon/Wed/Fri only: on a Tuesday the Wednesday contract is the nearest
    assert iq.pick_expiration(["20261209", "20261207"], date(2026, 12, 8)) == "20261209"


def test_pick_expiration_none_left():
    assert iq.pick_expiration(["20261204"], date(2026, 12, 8)) is None


def test_pick_strikes_centres_on_spot():
    strikes = [645, 646, 647, 648, 649, 650, 651]
    assert iq.pick_strikes(strikes, 647.69, 2) == [646, 647, 648, 649, 650]


def test_pick_strikes_half_dollar_grid_and_edges():
    assert iq.pick_strikes([48.5, 47, 47.5, 48], 47.72, 2) == [47, 47.5, 48, 48.5]


def test_contracts_merge_held_and_dedupe():
    held = [{"ticker": "QQQ", "option_type": "put", "strike": 648.0, "expiration": "2026-12-07"},
            {"ticker": "QQQ", "option_type": "call", "strike": 660.0, "expiration": "2026-12-09"},
            {"ticker": "SPY", "option_type": "call", "strike": 700.0, "expiration": "2026-12-07"}]
    out = iq.contracts_to_quote("QQQ", "20261207", [648.0], held)
    assert out == [("call", 648.0, "20261207"), ("call", 660.0, "20261209"),
                   ("put", 648.0, "20261207")]


def test_num_cleans_nan_and_minus_one():
    assert iq.num(float("nan")) is None
    assert iq.num(-1) is None
    assert iq.num(None) is None
    assert iq.num(math.inf) is None
    assert iq.num(2.5) == 2.5


def test_data_type_label():
    assert [iq.data_type_label(c) for c in (1, 2, 3, 4, None)] == \
        ["live", "frozen", "delayed", "delayed_frozen", None]


class FakeTicker:
    def __init__(self, contract, bid, ask, last=math.nan, data_type=1, price=None):
        self.contract, self.bid, self.ask, self.last = contract, bid, ask, last
        self.bidSize, self.askSize, self.marketDataType = 10.0, 20.0, data_type
        self._price = price

    def marketPrice(self):
        return self._price


class FakeIB:
    RequestTimeout = 0                 # ib_async's default: wait forever

    def __init__(self, quotes=None, unqualified=(), connect_error=None):
        self.connect_kwargs, self.data_type, self.connected = None, None, False
        self.quotes, self.unqualified, self.connect_error = quotes or {}, set(unqualified), connect_error

    def connect(self, **kwargs):
        if self.connect_error:
            raise self.connect_error
        self.connect_kwargs, self.connected = kwargs, True

    def isConnected(self):
        return self.connected

    def disconnect(self):
        self.connected = False

    def reqMarketDataType(self, code):
        self.data_type = code

    def qualifyContracts(self, *contracts):
        return [None if (c.right, c.strike) in self.unqualified else c for c in contracts]

    def reqTickers(self, *contracts):
        out = []
        for c in contracts:
            if getattr(c, "secType", "") == "STK":
                out.append(FakeTicker(c, 1, 1, price=647.5))
            else:
                bid, ask, kind = self.quotes.get((c.right, c.strike), (math.nan, math.nan, 1))
                out.append(FakeTicker(c, bid, ask, data_type=kind))
        return out

    def reqSecDefOptParams(self, symbol, fut_exchange, sec_type, con_id):
        return [SimpleNamespace(exchange="CBOE", tradingClass=symbol, expirations={"20261207"}, strikes={1.0}),
                SimpleNamespace(exchange="SMART", tradingClass="2" + symbol, expirations={"20261211"},
                                strikes={2.0}),
                SimpleNamespace(exchange="SMART", tradingClass=symbol,
                                expirations={"20261209", "20261207"}, strikes={648.0, 647.0})]


def test_connect_is_read_only():
    ib = FakeIB()
    source = iq.IBQuoteSource(ib, "127.0.0.1", 4001, 31)
    source.connect()
    assert ib.connect_kwargs["readonly"] is True
    assert ib.connect_kwargs["port"] == 4001 and ib.connect_kwargs["clientId"] == 31
    assert ib.data_type == 3
    assert source.is_connected()


def test_requests_time_out():
    # 2026-12-07: the feed's first poll after the open never returned (one
    # request got no reply and RequestTimeout 0 waits forever), so it recorded
    # nothing from 09:30 to 11:37 ET. A timeout turns that into one failed
    # ticker in the log, and the next poll tries again.
    ib = FakeIB()
    iq.IBQuoteSource(ib, "127.0.0.1", 4001, 31)
    assert ib.RequestTimeout == iq.REQUEST_TIMEOUT
    assert 30 <= iq.REQUEST_TIMEOUT <= 120         # a TQQQ quote round took 14 s


def test_chain_uses_the_smart_row_of_the_tickers_own_class():
    source = iq.IBQuoteSource(FakeIB(), "127.0.0.1", 4001, 31)
    source._con_ids["QQQ"] = 1
    assert source.chain("QQQ", date(2026, 12, 7)) == (["20261207", "20261209"], [647.0, 648.0])


def test_spot_reads_the_share_price():
    source = iq.IBQuoteSource(FakeIB(), "127.0.0.1", 4001, 31)
    assert source.spot("QQQ") == 647.5


def test_quotes_builds_rows_and_skips_unknown_contracts():
    ib = FakeIB(quotes={("C", 648.0): (3.1, 3.15, 1), ("P", 648.0): (math.nan, 2.0, 3)},
                unqualified={("C", 999.0)})
    source = iq.IBQuoteSource(ib, "127.0.0.1", 4001, 31)
    rows = source.quotes("QQQ", [("call", 648.0, "20261207"), ("put", 648.0, "20261207"),
                                 ("call", 999.0, "20261207")])
    assert rows == [
        {"option_type": "call", "strike": 648.0, "expiration": "2026-12-07", "bid": 3.1,
         "ask": 3.15, "bid_size": 10.0, "ask_size": 20.0, "last": None, "data_type": "live"},
        {"option_type": "put", "strike": 648.0, "expiration": "2026-12-07", "bid": None,
         "ask": 2.0, "bid_size": 10.0, "ask_size": 20.0, "last": None, "data_type": "delayed"},
    ]


@pytest.mark.parametrize("path", ["data/ib_quotes.py", "ib_feed.py"])
def test_no_order_api_in_feed_code(path):
    file = ROOT / path
    if not file.exists():
        pytest.skip(f"{path} not written yet")
    text = file.read_text(encoding="utf-8")
    assert not re.search(r"placeOrder|cancelOrder|reqGlobalCancel|\bOrder\(", text)
