from datetime import date

from webapi import benchmarks as b

CLOSES = [(date(2026, 11, 20), 100.0), (date(2026, 11, 23), 102.0), (date(2026, 11, 24), 110.0)]


def test_since_return_uses_last_close_before_start():
    assert b.since_return("X", date(2026, 11, 23), closes=CLOSES) == 10.000000000000009
    assert round(b.since_return("X", date(2026, 11, 24), closes=CLOSES), 4) == round((110 / 102 - 1) * 100, 4)
    assert b.since_return("X", date(2026, 1, 1), closes=CLOSES) == 10.000000000000009   # before history: first close
    assert b.since_return("X", date(2026, 11, 24), closes=[]) is None


def test_vwce_is_converted_to_usd(monkeypatch):
    returns = {"SPY": 5.0, "VWCE.DE": 2.0, "EURUSD=X": 1.0}
    monkeypatch.setattr(b, "since_return", lambda s, since: returns[s])
    out = b.benchmarks(date(2026, 11, 1))
    assert out == {"spy_pct": 5.0, "vwce_pct": round((1.02 * 1.01 - 1) * 100, 2)}
    assert b.benchmarks(None) == {"spy_pct": None, "vwce_pct": None}
