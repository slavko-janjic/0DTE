"""The lines on the Home page: running results, one point per trading day."""
from datetime import date, datetime
from zoneinfo import ZoneInfo

from webapi import trends

ET = ZoneInfo("America/New_York")
CONFIG = {"market_hours": {"open": "09:30", "close": "16:00", "timezone": "America/New_York"},
          "market_holidays": ["2026-12-25"], "market_half_days": ["2026-12-24"]}


def closed(day, pnl):
    return {"status": "closed", "pnl": pnl,
            "exit_time": datetime(2026, 12, day, 11, tzinfo=ET).astimezone(ZoneInfo("UTC")).isoformat()}


def test_the_total_runs_on_and_days_without_a_trade_stay_flat():
    rows = [closed(17, 100.0), closed(17, -40.0), closed(22, -10.0)]
    assert trends.running_total(rows, CONFIG, date(2026, 12, 23)) == [
        ["2026-12-16", 0.0],                          # starts from nothing, the trading day before
        ["2026-12-17", 60.0], ["2026-12-18", 60.0],   # the weekend is skipped
        ["2026-12-21", 60.0], ["2026-12-22", 50.0], ["2026-12-23", 50.0]]


def test_open_and_unpriced_trades_are_left_out_and_no_trades_means_no_line():
    rows = [{"status": "open", "pnl": None, "exit_time": None}]
    assert trends.running_total(rows, CONFIG, date(2026, 12, 23)) == []


def test_a_bots_line_is_its_return_and_ends_at_the_return_shown_beside_it():
    rows = [closed(22, 500.0)]
    assert trends.return_line(rows, 10000, 6.5, CONFIG, date(2026, 12, 23)) == [
        ["2026-12-21", 0.0], ["2026-12-22", 5.0], ["2026-12-23", 6.5]]


def test_an_ai_agents_line_comes_from_its_recorded_closes():
    closes = [{"date": "2026-12-22", "equity": 5050.0}, {"date": "2026-12-23", "equity": 4950.0}]
    assert trends.equity_line(closes, 5000, -1.0) == [["2026-12-22", 1.0], ["2026-12-23", -1.0]]
    # a later mark belongs to the day being shown, not to the last close
    assert trends.equity_line(closes, 5000, 2.0, date(2026, 12, 24)) == [
        ["2026-12-22", 1.0], ["2026-12-23", -1.0], ["2026-12-24", 2.0]]
    assert trends.equity_line([], 5000, 0.0) == []
