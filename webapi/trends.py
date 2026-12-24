"""The small lines on the Home page: a running result with one point per
trading day, so a stretch without trades reads as flat, not as missing."""
from __future__ import annotations

from datetime import date, datetime, timedelta

from paper_trading.engine import daily_realized_pnl
from worker import _is_trading_day as is_trading_day


def _trading_days(config: dict, first: date, last: date) -> list[date]:
    days = (first + timedelta(days=i) for i in range((last - first).days + 1))
    return [day for day in days if is_trading_day(config, day)]


def running_total(rows, config: dict, end: date) -> list[list]:
    """[[day, realized P&L so far], ...] from the trading day before the first
    closed trade (at 0) up to `end`. Empty when nothing has closed."""
    tz = config["market_hours"]["timezone"]
    by_day = daily_realized_pnl([row for row in rows if row["status"] == "closed"], tz_name=tz)
    by_day = {day: pnl for day, pnl in by_day.items() if day <= end}
    if not by_day:
        return []
    first = min(by_day)
    before = first - timedelta(days=1)
    while not is_trading_day(config, before):
        before -= timedelta(days=1)
    total, out = 0.0, [[before.isoformat(), 0.0]]
    for day in sorted(set(_trading_days(config, first, end)) | set(by_day)):
        total += by_day.get(day, 0.0)
        out.append([day.isoformat(), round(total, 2)])
    return out


def return_line(rows, start: float, now_pct: float | None, config: dict, end: date) -> list[list]:
    """A bot's return in % of its starting money. The last point is the return
    shown beside it, which also counts what is still open."""
    line = [[day, round(total / start * 100, 2)] for day, total in running_total(rows, config, end)]
    if line and now_pct is not None:
        line[-1][1] = round(now_pct, 2)
    return line


def equity_line(closes, start: float, now_pct: float | None, day: date | None = None) -> list[list]:
    """The same for an AI agent, from the closes the worker records: it holds
    overnight, so its closed trades alone would miss most of its result."""
    line = [[row["date"], round((row["equity"] / start - 1) * 100, 2)] for row in closes]
    if line and now_pct is not None:
        if day is not None and day.isoformat() > line[-1][0]:
            line.append([day.isoformat(), round(now_pct, 2)])
        else:
            line[-1][1] = round(now_pct, 2)
    return line
