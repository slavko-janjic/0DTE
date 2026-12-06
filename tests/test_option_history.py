"""option_history: Alpaca option-bar parsing, pagination, and the cache."""
from datetime import date

from data import option_history as oh


class FakeResponse:
    def __init__(self, payload, status=200):
        self._payload, self.status_code = payload, status

    def json(self):
        return self._payload

    def raise_for_status(self):
        if self.status_code >= 400:
            raise RuntimeError(self.status_code)


class FakeHttp:
    def __init__(self, pages):
        self.pages, self.calls = list(pages), []

    def get(self, url, headers=None, params=None, timeout=None):
        self.calls.append(dict(params))
        return self.pages.pop(0)


def _bar(t, vw, n=5):
    return {"t": t, "vw": vw, "n": n, "o": vw, "h": vw, "l": vw, "c": vw, "v": 10}


def test_parse_symbol():
    assert oh.parse_symbol("SPY240216C00500000") == ("call", 500.0)
    assert oh.parse_symbol("QQQ261204P00655500") == ("put", 655.5)


def test_fetch_day_follows_pages_and_keys_minutes_in_market_time():
    page1 = FakeResponse({"bars": {"SPY240216C00500000": [_bar("2024-02-16T15:00:00Z", 1.2)]},
                          "next_page_token": "abc"})
    page2 = FakeResponse({"bars": {"SPY240216P00500000": [_bar("2024-02-16T15:01:00Z", 0.9),
                                                          _bar("2024-02-16T21:00:00Z", 0.1)]},
                          "next_page_token": None})
    http = FakeHttp([page1, page2])
    rows = oh.fetch_day("SPY", date(2024, 2, 16), {("call", 500.0), ("put", 500.0)},
                        ("k", "s"), http=http, pause=0)
    assert rows == [("call", 500.0, 30, 1.2, 5), ("put", 500.0, 31, 0.9, 5)]   # 16:00 dropped
    assert http.calls[0]["symbols"] == "SPY240216C00500000,SPY240216P00500000"
    assert http.calls[1]["page_token"] == "abc"


def test_fetch_day_retries_rate_limits(monkeypatch):
    monkeypatch.setattr(oh.time, "sleep", lambda s: None)
    http = FakeHttp([FakeResponse({}, 429), FakeResponse({"bars": {}, "next_page_token": None})])
    assert oh.fetch_day("SPY", date(2024, 2, 16), {("call", 500.0)}, ("k", "s"), http=http, pause=0) == []
    assert len(http.calls) == 2


def test_cache_round_trip_and_manifest_skips_fetched_days(tmp_path):
    day = date(2024, 2, 16)
    page = FakeResponse({"bars": {"SPY240216C00500000": [_bar("2024-02-16T15:00:00Z", 1.2)]}})
    http = FakeHttp([page])
    needs = {day: {("call", 500.0)}}
    assert oh.update_cache(tmp_path, "SPY", needs, ("k", "s"), http=http, log=lambda m: None, pause=0) == 1
    assert oh.load_legbars(tmp_path, "SPY")[day][("call", 500.0)] == {30: 1.2}
    assert oh.fetched_days(tmp_path, "SPY") == {day}
    # fetched already: no request
    assert oh.update_cache(tmp_path, "SPY", needs, ("k", "s"), http=FakeHttp([]),
                           log=lambda m: None, pause=0) == 0
