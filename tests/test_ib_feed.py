"""The IB quote feed: its tables, the per-cycle poll, and the reconnect logic.
No network and no gateway: a fake quote source stands in for IBQuoteSource."""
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
