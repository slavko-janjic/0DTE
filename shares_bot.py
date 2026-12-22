"""The paper shares bot (config `share_bots`): one step per worker cycle.

docs/superpowers/specs/2026-12-23-shares-bot-design.md. Paper only - nothing
here can reach a broker. The worker calls step() every cycle, open or closed; most
calls find no check due and no position to close, and cost one database read.
"""
from __future__ import annotations

from dataclasses import dataclass
from datetime import date, datetime, timedelta, timezone
from pathlib import Path

from analytics import session_lab
from data import history, market_data
from paper_trading import shares
from storage import shares as book

SETTLE_AFTER = 391              # a minute past the close: the last bar has printed


@dataclass(frozen=True)
class Clock:
    today: date
    minutes: float              # since the open, market time
    trading_day: bool
    half_day: bool
    previous_session: date
    half_days: frozenset = frozenset()


class LiveFeed:
    """Past 30-minute bars from Alpaca (once a day per ticker), today's and the last
    few days' 1-minute bars from Yahoo."""

    def __init__(self, data_dir: Path):
        self.data_dir, self._past = Path(data_dir), {}

    def past(self, ticker: str, today: date) -> list:
        if (ticker, today) not in self._past:
            midnight = datetime(today.year, today.month, today.day, tzinfo=timezone.utc)
            rows = history.fetch_bars(ticker, midnight - timedelta(days=45), midnight,
                                      history.load_keys(self.data_dir), timeout=15, timeframe="30Min")
            self._past = {k: v for k, v in self._past.items() if k[1] == today}
            self._past[(ticker, today)] = rows
        return self._past[(ticker, today)]

    def live(self, ticker: str) -> list:
        frame = market_data.get_intraday_bars(ticker, "1m", "5d")
        if frame is None:
            return []
        return session_lab.sessions_from_bars(
            (ts.to_pydatetime(), r.Open, r.High, r.Low, r.Close, r.Volume) for ts, r in frame.iterrows())


_feeds: dict = {}


def step(config: dict, db_path: str, clock: Clock, feed=None) -> None:
    """Closes what must be closed and acts on a check that is due. A ticker that
    fails is logged and tried again next cycle; nothing escapes to the worker."""
    for bot in config.get("share_bots") or []:
        for ticker in bot["tickers"]:
            try:
                if feed is None:
                    feed = _feeds.setdefault(db_path, LiveFeed(Path(db_path).parent))
                _step(bot, ticker, db_path, clock, feed)
            except Exception as exc:  # noqa: BLE001 - never stop the trading loop
                print(f"[{ticker}] SHARES {bot.get('name')}: {type(exc).__name__}: {exc}")


def _on(sessions: list, day: date):
    return next((s for s in sessions if s.day == day), None)


def _closing(bot: dict, trade, price: float, reason: str) -> dict:
    out = shares.fill(price, -trade["side"], bot["slippage_bps"])
    fees = 2 * bot["fee_per_order"]
    return {"id": trade["id"], "price": out, "reason": reason, "fees": fees,
            "pnl": shares.pnl(trade["side"], trade["shares"], trade["entry_price"], out, fees)}


def _step(bot: dict, ticker: str, db_path: str, clock: Clock, feed) -> None:
    name = bot["name"]
    trade = book.open_trade(db_path, name, ticker)
    if trade is not None:
        day = date.fromisoformat(trade["day"])
        if day < clock.today or clock.minutes >= SETTLE_AFTER:
            session = _on(feed.live(ticker), day)
            price = shares.closing_price(session) if session else None
            if price is None:
                return                              # not there yet: try again next cycle
            closing = _closing(bot, trade, price, "close")
            book.close_trade(db_path, closing)
            print(f"[{ticker}] SHARES {name}: closed at the bell @ ${price:.2f} (P&L ${closing['pnl']:+,.2f})")
            trade = None

    if not clock.trading_day or clock.half_day:
        return
    done = book.checks(db_path, name, ticker, clock.today)
    minute = shares.due_check(clock.minutes, done[-1]["minute"] if done else None)
    if minute is None:
        return
    known = shares.levels(feed.past(ticker, clock.today), clock.previous_session, clock.half_days)
    session = _on(feed.live(ticker), clock.today)
    seen = shares.decide(session, minute, known) if known and session else None
    if seen is None:
        print(f"[{ticker}] SHARES {name}: no usable data for the check at minute {minute}, will retry")
        return
    held, wanted, quote = trade["side"] if trade else 0, seen["wanted"], shares.latest_price(session)
    closing = opening = None
    if wanted != held:
        if trade:
            closing = _closing(bot, trade, quote, "flip" if wanted else "faded")
        if wanted:
            opening = {"side": wanted, "shares": shares.size(quote, bot["position_dollars"]),
                       "price": shares.fill(quote, wanted, bot["slippage_bps"])}
    book.record_check(db_path, name, ticker, clock.today, minute, seen, held, quote, closing, opening)
    if closing:
        print(f"[{ticker}] SHARES {name}: closed, {closing['reason']} @ ${quote:.2f} (P&L ${closing['pnl']:+,.2f})")
    if opening:
        print(f"[{ticker}] SHARES {name}: {'long' if wanted > 0 else 'short'} {opening['shares']} @ ${quote:.2f}")
