"""data.history: Alpaca bar download (pagination, regular hours, no partial
years), key loading, and the on-disk cache. No network: a fake http client."""
import json
from datetime import date, datetime, timezone

import pytest

from data import history


class FakeResponse:
    def __init__(self, payload, status=200):
        self.payload, self.status = payload, status

    def json(self):
        return self.payload

    def raise_for_status(self):
        if self.status >= 400:
            raise RuntimeError(f"HTTP {self.status}")


class FakeHttp:
    def __init__(self, pages):
        self.pages, self.calls = list(pages), []

    def get(self, url, headers=None, params=None, timeout=None):
        self.calls.append(dict(params))
        return self.pages.pop(0)


def _bar(iso):
    return {"t": iso, "o": 1, "h": 2, "l": 0.5, "c": 1.5, "v": 100}


def test_fetch_follows_pages_and_keeps_regular_hours():
    http = FakeHttp([
        FakeResponse({"bars": [_bar("2024-03-11T13:29:00Z"),        # 09:29 EDT: pre-market
                               _bar("2024-03-11T13:30:00Z")],        # 09:30 EDT
                      "next_page_token": "abc"}),
        FakeResponse({"bars": [_bar("2024-03-11T19:59:00Z"),        # 15:59
                               _bar("2024-03-11T20:00:00Z")],        # 16:00: after the bell
                      "next_page_token": None}),
    ])
    rows = history.fetch_bars("SPY", datetime(2024, 1, 1, tzinfo=timezone.utc),
                              datetime(2025, 1, 1, tzinfo=timezone.utc), ("k", "s"), http=http)
    assert [r[0].hour for r in rows] == [13, 19]
    assert http.calls[1]["page_token"] == "abc"
    assert http.calls[0]["feed"] == "sip" and http.calls[0]["adjustment"] == "all"


def test_raw_prices_can_be_requested_for_strike_picking(tmp_path):
    # the adjusted series sits up to ~$15 below SPY's traded price in 2024
    # (dividends), which picks the wrong option strikes
    page = FakeResponse({"bars": [_bar("2024-03-11T13:30:00Z")], "next_page_token": None})
    http = FakeHttp([page])
    history.update_cache(history.raw_dir(tmp_path), "SPY", ("k", "s"), date(2024, 6, 1),
                         first_year=2024, http=http, log=lambda *_: None, adjustment="raw")
    assert http.calls[0]["adjustment"] == "raw"
    assert history.load_bars(history.raw_dir(tmp_path), "SPY")
    assert not history.load_bars(tmp_path, "SPY")             # kept apart from the adjusted cache


def test_a_failed_page_leaves_no_partial_year(tmp_path):
    http = FakeHttp([FakeResponse({"bars": [_bar("2024-03-11T13:30:00Z")],
                                   "next_page_token": "x"}),
                     FakeResponse({}, status=429)])
    with pytest.raises(RuntimeError):
        history.update_cache(tmp_path, "SPY", ("k", "s"), date(2025, 6, 1),
                             first_year=2024, http=http, log=lambda *_: None)
    assert list(tmp_path.glob("*")) == []


def test_finished_years_are_fetched_once(tmp_path):
    page = FakeResponse({"bars": [_bar("2024-12-31T14:30:00Z")], "next_page_token": None})
    http = FakeHttp([page, page, page])
    history.update_cache(tmp_path, "SPY", ("k", "s"), date(2025, 6, 1), first_year=2024,
                         http=http, log=lambda *_: None)
    assert len(http.calls) == 2                                   # 2024 and 2025
    history.update_cache(tmp_path, "SPY", ("k", "s"), date(2025, 6, 1), first_year=2024,
                         http=http, log=lambda *_: None)
    assert len(http.calls) == 3                                   # only the current year again
    rows = history.load_bars(tmp_path, "SPY")
    assert rows[0][0] == datetime(2024, 12, 31, 14, 30, tzinfo=timezone.utc)
    assert rows[0][4] == 1.5


def _year_end_page(*stamps):
    return FakeResponse({"bars": [_bar(t) for t in stamps], "next_page_token": None})


def test_a_year_file_that_stops_early_is_completed_after_new_year(tmp_path):
    # 2026-12-05's run left 2026 ending on Dec 4; it was then taken for finished
    history.write_year(history.year_file(tmp_path, "SPY", 2026),
                       [(datetime(2026, 12, 4, 14, 30, tzinfo=timezone.utc), 1, 2, 0.5, 1.5, 10)])
    http = FakeHttp([_year_end_page("2026-12-04T14:30:00Z", "2026-12-31T14:30:00Z"), _year_end_page()])
    written = history.update_cache(tmp_path, "SPY", ("k", "s"), date(2027, 1, 31), first_year=2026,
                                   http=http, log=lambda *_: None)
    assert written == [2026, 2027]
    assert http.calls[0]["end"].startswith("2027-01-01")
    assert history.load_bars(tmp_path, "SPY")[-1][0].date() == date(2026, 12, 31)


def test_a_year_ending_on_a_weekend_is_finished_on_its_last_friday(tmp_path):
    history.write_year(history.year_file(tmp_path, "SPY", 2023),       # Dec 31, 2023 was a Sunday
                       [(datetime(2023, 12, 29, 14, 30, tzinfo=timezone.utc), 1, 2, 0.5, 1.5, 10)])
    http = FakeHttp([_year_end_page()])
    assert history.update_cache(tmp_path, "SPY", ("k", "s"), date(2024, 6, 1), first_year=2023,
                                http=http, log=lambda *_: None) == [2024]


def test_an_empty_finished_year_is_not_fetched_again(tmp_path):
    history.write_year(history.year_file(tmp_path, "XLC", 2016), [])   # not listed yet
    http = FakeHttp([_year_end_page()])
    assert history.update_cache(tmp_path, "XLC", ("k", "s"), date(2017, 6, 1), first_year=2016,
                                http=http, log=lambda *_: None) == [2017]


@pytest.mark.parametrize("today", [date(2027, 1, 1), date(2027, 2, 1)])
def test_the_monthly_signal_check_still_updates_the_old_year(tmp_path, monkeypatch, today):
    import research

    class Today(date):
        @classmethod
        def today(cls):
            return today

    class Fetched(Exception):
        pass

    def stop(cache):
        raise Fetched

    asked = []

    def get(url, headers, params, timeout):
        asked.append(params["start"][:4])
        return _year_end_page("2026-12-30T14:30:00Z")

    for ticker in research.TICKERS:
        history.write_year(history.year_file(tmp_path, ticker, 2026),
                           [(datetime(2026, 12, 4, 14, 30, tzinfo=timezone.utc), 1, 2, 0.5, 1.5, 10)])
    monkeypatch.setattr(research, "date", Today)
    monkeypatch.setattr(research, "_paths", lambda config: (tmp_path / "x.db", tmp_path))
    monkeypatch.setattr(history, "load_keys", lambda d: ("k", "s"))
    monkeypatch.setattr(history.requests, "get", get)
    monkeypatch.setattr(history, "update_vix", stop)
    with pytest.raises(Fetched):
        research.cmd_oos({}, "2026-09-01", fetch=True)
    assert asked.count("2026") == len(research.TICKERS)


def _no_key_env(monkeypatch):
    for name in ("ALPACA_KEY_ID", "ALPACA_SECRET_KEY", "ALPACA_API_KEY_ID", "ALPACA_API_SECRET_KEY"):
        monkeypatch.delenv(name, raising=False)


def test_keys_prefer_the_brokers_secrets_env_pair_over_the_old_file(tmp_path, monkeypatch):
    _no_key_env(monkeypatch)
    (tmp_path / "alpaca_keys.json").write_text(json.dumps({"key_id": "old", "secret_key": "old-s"}))
    (tmp_path / "secrets.env").write_bytes("\ufeffALPACA_API_KEY_ID=new\nALPACA_API_SECRET_KEY='new-s'\n"
                                           .encode("utf-8"))
    assert history.load_keys(tmp_path) == ("new", "new-s")
    monkeypatch.setenv("ALPACA_KEY_ID", "env-a")
    monkeypatch.setenv("ALPACA_SECRET_KEY", "env-b")
    assert history.load_keys(tmp_path) == ("env-a", "env-b")          # an explicit override still wins


def test_keys_from_file_or_environment(tmp_path, monkeypatch):
    _no_key_env(monkeypatch)
    with pytest.raises(history.MissingKeys, match="alpaca_keys.json"):
        history.load_keys(tmp_path)
    (tmp_path / "alpaca_keys.json").write_text(json.dumps({"key_id": "a", "secret_key": "b"}))
    assert history.load_keys(tmp_path) == ("a", "b")
    monkeypatch.setenv("ALPACA_KEY_ID", "env-a")
    monkeypatch.setenv("ALPACA_SECRET_KEY", "env-b")
    assert history.load_keys(tmp_path) == ("env-a", "env-b")


def test_coarser_bars_can_be_requested():
    http = FakeHttp([FakeResponse({"bars": [], "next_page_token": None})])
    history.fetch_bars("RSP", datetime(2024, 1, 1, tzinfo=timezone.utc),
                       datetime(2025, 1, 1, tzinfo=timezone.utc), ("k", "s"), http=http, timeframe="30Min")
    assert http.calls[0]["timeframe"] == "30Min"
