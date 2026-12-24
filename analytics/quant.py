"""What the forum's quant reports, computed from the bots' own books. No model
is involved here, so nothing in it can be made up.

Two questions:
- `scoreboard`: how is every bot doing, and has it traded on enough days to say
  anything? The bar is the one in LLM_AGENT_RULES.md: 20 clusters and t >= 2, or
  more when more bots are compared at once.
- `losing_trades`: why did the losers lose? Judged by what the share price did
  afterwards, next to the same count for the bots that pick at random.
"""
from __future__ import annotations

import bisect
import json
import math
from collections import defaultdict
from datetime import date, datetime, timedelta
from zoneinfo import ZoneInfo

from analytics.agent_review import MIN_CLUSTERS, _intrinsic, bar, load_trades, stats
from paper_trading.engine import daily_realized_pnl
from storage import db as storage
from storage import shares as share_book

COIN = "agent_coin"
GAIN_LOST = 1.25              # "had a gain": worth at least 25% more than it cost at some point
CLOSE_GAP = timedelta(minutes=10)      # the last share price must be this near the bell to stand for the close

CAUSES = {
    "came_back": "stopped out, and later that day worth more than it had cost",
    "gave_back": "up 25% or more, then lost it",
    "wrong_way": "the share price went the other way",
    "too_small": "right direction, but the move didn't cover the option's price",
}


def _tz(config: dict) -> ZoneInfo:
    return ZoneInfo(config.get("market_hours", {}).get("timezone", "America/New_York"))


def t_stat(values: list[float]) -> float | None:
    n = len(values)
    if n < 2:
        return None
    mean = sum(values) / n
    sd = math.sqrt(sum((v - mean) ** 2 for v in values) / (n - 1))
    return mean / (sd / math.sqrt(n)) if sd else None


# --- scoreboard -------------------------------------------------------------------

def _rule_books(db_path: str, config: dict) -> dict[str, tuple[list, float]]:
    """{bot: (its trades, starting balance)} for the rule bots and share bots."""
    default = config.get("account", {}).get("starting_balance", 10000)
    books = {b["name"]: (storage.get_strategy_shadow_positions(db_path, b["name"]), b.get("starting_balance", default))
             for b in config.get("agents") or [] if b.get("name")}
    books.update({b["name"]: (share_book.trades(db_path, b["name"]), b.get("starting_balance", default))
                  for b in config.get("share_bots") or []})
    return books


def _by_day(rows, start: float, config: dict, until: date) -> dict[date, float]:
    """Realized result per day with a closed trade, in % of the starting balance."""
    pnl = daily_realized_pnl([r for r in rows if r["status"] == "closed"], tz_name=_tz(config).key)
    return {d: 100 * v / start for d, v in pnl.items() if d <= until}


def _verdict(n: int, unit: str, t: float | None, k: int) -> str:
    if n < MIN_CLUSTERS:
        return f"too early, {n} of {MIN_CLUSTERS} {unit}"
    if t is None or abs(t) < bar(k):
        return "luck could explain it"
    return "better than luck explains" if t > 0 else "worse than luck explains"


def scoreboard(db_path: str, config: dict, day: date, bots: list[dict]) -> list[dict]:
    """`bots` as the Home page lists them, each with what its record is worth:
    n (days or weeks with closed trades), t, verdict and, for the rule bots, the
    same against the coin on the days either of them traded."""
    books = _rule_books(db_path, config)
    agents = {a["name"]: a for a in config.get("llm_agents") or [] if a.get("name")}
    coin_rows, coin_start = books.get(COIN, ([], 1))
    coin = _by_day(coin_rows, coin_start, config, day)
    k = sum(1 for b in bots if b["trades"])
    out = []
    for b in bots:
        row = {key: b[key] for key in ("name", "label", "kind", "return_pct", "vs_spy_pts", "day_pnl", "open")}
        row["vs_coin_t"] = row["vs_coin"] = None
        if b["name"] in books:
            mine = _by_day(*books[b["name"]], config, day)
            n, t, unit = len(mine), t_stat(list(mine.values())), "trading days"
            if mine and coin and b["name"] != COIN and b["kind"] == "Rule bot":
                days = [d for d in set(mine) | set(coin) if d >= min(mine) and d >= min(coin)]
                gaps = [mine.get(d, 0.0) - coin.get(d, 0.0) for d in days]
                row["vs_coin_t"], row["vs_coin"] = t_stat(gaps), _verdict(len(gaps), unit, t_stat(gaps), k)
        else:
            control = agents.get(b["name"], {}).get("control", "spy")
            s = stats(load_trades(db_path, b["name"], control, day))
            n, t, unit = s["clusters"], s["t"], "trading days" if control == "coin" else "trading weeks"
        out.append({**row, "n": n, "unit": unit, "t": t, "verdict": _verdict(n, unit, t, k)})
    return out


# --- losing trades ------------------------------------------------------------------

def _prices(db_path: str, since: str) -> dict[tuple[str, date], tuple[list, list]]:
    """{(ticker, New York day): (times, share prices)} from the worker's minute readings."""
    out = defaultdict(lambda: ([], []))
    ny = ZoneInfo("America/New_York")
    with storage.connect(db_path) as conn:
        for r in conn.execute("SELECT ticker, timestamp, spot_price FROM signal_snapshots "
                              "WHERE timestamp >= ? AND spot_price IS NOT NULL ORDER BY timestamp", (since,)):
            at = datetime.fromisoformat(r["timestamp"])
            times, spots = out[(r["ticker"], at.astimezone(ny).date())]
            times.append(at)
            spots.append(r["spot_price"])
    return out


def _option_trades(db_path: str, config: dict) -> list[dict]:
    """Closed one-sided option trades of the rule bots and the autopilot. Manual
    trades are the owner's, and a straddle always loses one leg: neither counts."""
    out = []
    for bot in config.get("agents") or []:
        if isinstance(bot.get("follows"), list):
            continue
        control = str(bot.get("follows") or "").startswith("null_")
        out += [{**dict(r), "bot": bot["name"], "control": control}
                for r in storage.get_strategy_shadow_positions(db_path, bot["name"]) if r["status"] == "closed"]
    out += [{**dict(r), "bot": "autopilot", "control": False}
            for r in storage.get_closed_positions(db_path) if r["opened_by"] == "auto"]
    return [t for t in out if t["exit_time"] and t["pnl"] is not None and t["exit_price"] is not None]


def judge(trade: dict, prices: dict, close: datetime) -> dict | None:
    """What became of a same-day option after it was sold. None when the share
    prices around it are missing. Later values are what the option would have paid
    if exercised, the least it can have been worth, so "came back" is never a guess."""
    entry, exit_ = (datetime.fromisoformat(trade[c]) for c in ("entry_time", "exit_time"))
    day = close.date()
    times, spots = prices.get((trade["ticker"], day), ([], []))
    if trade["expiration"] != day.isoformat() or not times:
        return None
    end = bisect.bisect_right(times, close)
    at_entry = bisect.bisect_right(times, entry) - 1
    if end == 0 or close - times[end - 1] > CLOSE_GAP or at_entry < 0 or entry - times[at_entry] > CLOSE_GAP:
        return None
    worth = lambda spot: _intrinsic(trade["option_type"], trade["strike"], spot)    # noqa: E731
    later = [worth(s) for s in spots[bisect.bisect_right(times, exit_):end]]
    last = spots[end - 1]
    moved = (last - spots[at_entry]) * (1 if trade["option_type"] == "call" else -1)
    if later and max(later) > trade["entry_price"]:
        cause = "came_back"
    elif (trade["max_price"] or 0) >= GAIN_LOST * trade["entry_price"]:
        cause = "gave_back"
    else:
        cause = "wrong_way" if moved <= 0 else "too_small"
    return {"cause": cause, "sold": trade["exit_price"], "at_close": worth(last), "paid": trade["entry_price"]}


def losing_trades(db_path: str, config: dict, first: date, last: date) -> dict:
    """The option trades closed from `first` to `last`, losers sorted by cause.

    Several bots often hold the very same option, so a trade counts once however
    many held it (same option, day and minute of sale). `stops`: every stop-loss
    sale, and whether holding on to the close would have paid more or less."""
    from worker import session_bounds
    tz = _tz(config)
    trades = [t for t in _option_trades(db_path, config)
              if first <= datetime.fromisoformat(t["exit_time"]).astimezone(tz).date() <= last]
    prices = _prices(db_path, min((t["entry_time"] for t in trades), default="9")[:10])
    sides = {}
    for side in ("bots", "random"):
        seen, causes = set(), dict.fromkeys(CAUSES, 0)
        out = {"trades": 0, "losers": 0, "unknown": 0, "days": set(), "causes": causes,
               "stops": {"n": 0, "better": 0, "worse": 0, "gain_pct": []}}
        for t in trades:
            sold = datetime.fromisoformat(t["exit_time"]).astimezone(tz)
            key = (t["ticker"], t["option_type"], t["strike"], sold.strftime("%Y-%m-%d %H:%M"))
            if t["control"] != (side == "random") or key in seen:
                continue
            seen.add(key)
            out["trades"] += 1
            out["days"].add(sold.date())
            lost, stopped = t["pnl"] < 0, t["exit_reason"] == "stop_loss"
            out["losers"] += lost
            if not (lost or stopped):
                continue
            j = judge(t, prices, session_bounds(config, sold.date())[1])
            if j is None:
                out["unknown"] += lost
                continue
            if lost:
                causes[j["cause"]] += 1
            if stopped:
                s = out["stops"]
                s["n"] += 1
                s["better" if j["at_close"] > j["sold"] else "worse"] += 1
                s["gain_pct"].append(100 * (j["at_close"] - j["sold"]) / j["paid"])
        gains = out["stops"].pop("gain_pct")
        out["stops"]["avg_gain_pct"] = sum(gains) / len(gains) if gains else None
        out["days"] = len(out["days"])
        sides[side] = out
    return sides


def losing_agent_trades(db_path: str, config: dict, first: date, last: date) -> list[dict]:
    """The AI agents' closed losers in the same stretch, each against its control."""
    out = []
    for a in config.get("llm_agents") or []:
        for t in load_trades(db_path, a["name"], a.get("control", "spy"), last):
            if t["closed"] >= first and t["pnl"] < 0:
                out.append({**t, "agent": a["name"], "label": a.get("label", a["name"])})
    return out
