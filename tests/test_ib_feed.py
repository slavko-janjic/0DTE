"""The IB quote feed: its tables, the per-cycle poll, and the reconnect logic.
No network and no gateway: a fake quote source stands in for IBQuoteSource."""
from datetime import datetime
from zoneinfo import ZoneInfo

import pytest

import ib_feed
from config import load_settings
from storage import db as storage


def test_ib_quote_rows_round_trip(tmp_path):
    db = tmp_path / "t.db"
    storage.init_db(db)
    rows = [{"option_type": "call", "strike": 648.0, "expiration": "2026-12-07", "bid": 3.1,
             "ask": 3.15, "bid_size": 10.0, "ask_size": 20.0, "last": None, "spot": 647.7,
             "data_type": "delayed", "minutes_since_open": 31.0},
            {"option_type": "put", "strike": 648.0, "expiration": "2026-12-07", "bid": None,
             "ask": 2.0, "data_type": "live"}]
    assert storage.insert_ib_quote_snapshots(db, "QQQ", rows, timestamp="2026-12-07T15:01:00+00:00") == 2
    storage.insert_ib_quote_snapshots(db, "SPY", rows[:1])
    got = storage.get_ib_quote_snapshots(db, "QQQ")
    assert [(r["option_type"], r["bid"], r["ask"], r["data_type"]) for r in got] == \
        [("call", 3.1, 3.15, "delayed"), ("put", None, 2.0, "live")]
    assert got[0]["timestamp"] == got[1]["timestamp"] == "2026-12-07T15:01:00+00:00"
    assert got[0]["spot"] == 647.7 and got[1]["last"] is None
    assert len(storage.get_ib_quote_snapshots(db)) == 3
    assert storage.insert_ib_quote_snapshots(db, "QQQ", []) == 0


def test_heartbeat_is_one_row(tmp_path):
    db = tmp_path / "t.db"
    storage.init_db(db)
    assert storage.get_ib_feed_heartbeat(db) is None
    storage.set_ib_feed_heartbeat(db, 11, False, None, "gateway down")
    storage.set_ib_feed_heartbeat(db, 12, True, "delayed", "rows 30, delayed")
    beat = storage.get_ib_feed_heartbeat(db)
    assert (beat["pid"], beat["connected"], beat["data_type"], beat["note"]) == \
        (12, 1, "delayed", "rows 30, delayed")


# --- the poll and the connection ---------------------------------------------
ET = ZoneInfo("America/New_York")
NOW = datetime(2026, 12, 7, 10, 1, tzinfo=ET)          # a Monday, 31 minutes after the open


class FakeSource:
    def __init__(self, fail=()):
        self.fail, self.asked = set(fail), {}

    def chain(self, ticker, today):
        if ticker in self.fail:
            raise LookupError(f"no chain for {ticker}")
        return ["20261207", "20261209"], [645.0, 646.0, 647.0, 648.0, 649.0, 650.0, 651.0]

    def spot(self, ticker):
        return 647.69

    def quotes(self, ticker, contracts):
        self.asked[ticker] = contracts
        return [{"option_type": side, "strike": k, "expiration": f"{e[:4]}-{e[4:6]}-{e[6:]}",
                 "bid": 1.0, "ask": 1.05, "data_type": "delayed"} for side, k, e in contracts]


def _config(tickers):
    config = load_settings()
    config["ib_feed"] = {**config["ib_feed"], "tickers": tickers}
    return config


def test_poll_records_atm_and_held_contracts(tmp_path):
    db = tmp_path / "t.db"
    storage.init_db(db)
    storage.open_shadow_position(db, "lab_x", "QQQ", "put", 660.0, "2026-12-09", 2.0, {})
    summary = ib_feed.poll_once(FakeSource(), _config(["QQQ"]), str(db), NOW)
    rows = storage.get_ib_quote_snapshots(db, "QQQ")
    assert summary == {"rows": 11, "data_type": "delayed", "errors": []}
    assert len(rows) == 11                                       # 5 strikes x 2 sides + the held put
    assert {(r["option_type"], r["strike"], r["expiration"]) for r in rows} >= {("put", 660.0, "2026-12-09")}
    assert rows[0]["spot"] == 647.69 and rows[0]["minutes_since_open"] == pytest.approx(31.0)


def test_one_ticker_failing_does_not_stop_others(tmp_path):
    db = tmp_path / "t.db"
    storage.init_db(db)
    summary = ib_feed.poll_once(FakeSource(fail={"SPY"}), _config(["SPY", "QQQ"]), str(db), NOW)
    assert summary["rows"] == 10
    assert len(summary["errors"]) == 1 and summary["errors"][0].startswith("SPY")
    assert storage.get_ib_quote_snapshots(db, "SPY") == []


class FakeLog:
    def __init__(self):
        self.lines = []

    def warning(self, msg, *args):
        self.lines.append(("warning", msg % args if args else msg))

    def info(self, msg, *args):
        self.lines.append(("info", msg % args if args else msg))


class FlakySource:
    def __init__(self, failures):
        self.failures, self.connects, self.up = failures, 0, False

    def is_connected(self):
        return self.up

    def connect(self):
        self.connects += 1
        if self.connects <= self.failures:
            raise ConnectionRefusedError("gateway not running")
        self.up = True


def test_connect_failure_backs_off_and_logs_once():
    source, log, sleeps = FlakySource(failures=3), FakeLog(), []
    connector = ib_feed.Connector(source, log, sleep=sleeps.append)
    assert [connector.ensure() for _ in range(3)] == [False, False, False]
    assert sleeps == [30, 60, 120]
    assert [kind for kind, _ in log.lines] == ["warning"]           # one line per outage
    assert connector.ensure() is True                               # gateway back
    assert log.lines[-1][0] == "info" and "back" in log.lines[-1][1]
    source.up = False
    assert connector.ensure() is True and sleeps == [30, 60, 120]   # backoff was reset


def test_backoff_stops_growing_at_five_minutes():
    source, sleeps = FlakySource(failures=10), []
    connector = ib_feed.Connector(source, FakeLog(), sleep=sleeps.append)
    for _ in range(6):
        connector.ensure()
    assert sleeps == [30, 60, 120, 240, 300, 300]


def test_reconnects_after_drop():
    source, log = FlakySource(failures=0), FakeLog()
    connector = ib_feed.Connector(source, log, sleep=lambda s: None)
    assert connector.ensure() is True and source.connects == 1
    assert connector.ensure() is True and source.connects == 1      # still up: no new connect
    source.up = False                                               # the gateway's daily restart
    assert connector.ensure() is True and source.connects == 2


def test_pause_survives_a_disconnect_during_the_wait():
    # The gateway's daily restart drops the socket; ib_async re-raises that
    # ConnectionError out of whatever ib.sleep() is running (2026-12-06 23:45:
    # it killed the feed). The pause swallows it so the next cycle reconnects.
    def sleep(seconds):
        raise ConnectionError("Socket disconnect")
    log = FakeLog()
    ib_feed.pause(sleep, 60, log)
    assert log.lines == [("info", "gateway dropped the connection during the wait")]


def test_pause_waits_normally():
    waited = []
    ib_feed.pause(waited.append, 60, FakeLog())
    assert waited == [60]


def test_settings_block_defaults():
    block = load_settings()["ib_feed"]
    assert block == {"enabled": True, "host": "127.0.0.1", "port": 4001, "client_id": 31,
                     "tickers": ["SPY", "QQQ", "TQQQ"], "strikes_each_side": 2, "poll_seconds": 60}
