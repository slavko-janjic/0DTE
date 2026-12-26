"""The Home page: the account, everything that is open, and every bot - rule
bots, the shares bot and the AI agents - in one list, whichever tables they keep
their books in. Reads SQLite only, like the other pages."""
from __future__ import annotations

from datetime import date, datetime, timedelta

from paper_trading.engine import calculate_pnl, daily_realized_pnl
from storage import agent_ledger as ledger
from storage import db as storage
from storage import shares as share_book
from webapi import llm_agents, payloads, trends
from worker import _is_trading_day as is_trading_day, last_completed_session, session_bounds


def shown_day(config: dict, now: datetime) -> dict:
    """The day the page's results are for: today once the market has opened,
    until then the last day that traded - so the morning (and the weekend) shows
    what happened instead of an empty today."""
    now = now.astimezone(payloads._tz(config))
    today = now.date()
    is_today = is_trading_day(config, today) and now >= session_bounds(config, today)[0]
    day = today if is_today else last_completed_session(config, now)
    return {"date": day.isoformat(), "is_today": is_today,
            "label": "Today" if is_today else f"{day:%a %b} {day.day}"}


def _closed_on(rows, tz, day: date) -> float:
    return sum(row["pnl"] or 0.0 for row in rows if row["status"] == "closed" and row["exit_time"]
               and datetime.fromisoformat(row["exit_time"]).astimezone(tz).date() == day)


def _ai_day_pnl(db_path: str, agent: str, equity: float | None, day: date, today: date) -> float | None:
    """Change in an AI agent's equity over `day`, from the closes the worker
    records (it holds overnight, so closed trades alone would miss most of it).
    None when that day's close wasn't recorded: no number beats a wrong one."""
    before = ledger.last_close_before(db_path, agent, day.isoformat())
    if before is None:
        return None
    after = ledger.last_close_before(db_path, agent, (day + timedelta(days=1)).isoformat())
    if after is not None and after["date"] == day.isoformat():
        return after["equity"] - before["equity"]
    return equity - before["equity"] if day == today and equity is not None else None


def _vs_spy(return_pct: float | None, spy_pct: float | None) -> float | None:
    return None if return_pct is None or spy_pct is None else return_pct - spy_pct


def _rule_bots(db_path: str, config: dict, tz, day: date) -> list[dict]:
    share_names = {bot["name"] for bot in config.get("share_bots") or []}
    out = []
    for bot in payloads.agents_payload(db_path, config)["agents"]:
        rows = (share_book.trades(db_path, bot["name"]) if bot["name"] in share_names
                else storage.get_strategy_shadow_positions(db_path, bot["name"]))
        control = str(bot["follows"] or "").startswith("null_")
        out.append({
            "name": bot["name"], "label": bot["label"], "about": bot["about"], "page": "rulebots",
            "kind": "Control" if control else "Rule bot",
            "equity": bot["equity"], "return_pct": bot["return_pct"],
            "vs_spy_pts": _vs_spy(bot["return_pct"], bot.get("spy_pct")),
            "day_pnl": payloads._num(_closed_on(rows, tz, day)),
            "trades": bot["trades"], "win_rate_pct": bot["win_rate_pct"],
            "open": len(bot["open"]), "since": bot["since"], "paused": bot.get("enabled") is False,
            "trend": trends.return_line(rows, bot["starting_balance"], bot["return_pct"], config, day),
        })
    return out


def _closes_since(db_path: str, agent: str, since: str | None) -> list:
    """Its recorded closes from the last one before `since`, the day its paper
    fills began: the practice days before that are not part of its result."""
    closes = ledger.closes(db_path, agent)
    before = [row for row in closes if since and row["date"] < since]
    return before[-1:] + closes[len(before):]


def _ai_agents(db_path: str, config: dict, day: date, today: date) -> tuple[list[dict], list[dict]]:
    """(rows for the list, their open positions)"""
    rows, held = [], []
    for agent in llm_agents.agents_payload(db_path, config)["agents"]:
        stats, book = agent["stats"], agent["book"] or {}
        rows.append({
            "name": agent["name"], "label": agent["label"], "about": agent["about"], "page": "agents",
            "kind": "AI agent",
            "equity": stats["equity"] if stats["equity"] is not None else agent["starting_balance"],
            "return_pct": stats["return_pct"], "vs_spy_pts": _vs_spy(stats["return_pct"], stats["spy_pct"]),
            "day_pnl": payloads._num(_ai_day_pnl(db_path, agent["name"], stats["equity"], day, today)),
            "trades": stats["trades"], "win_rate_pct": stats["win_rate_pct"],
            "open": stats["open_positions"], "since": stats["since"],
            "paused": bool(book.get("paused")) or agent["mode"] == "off",
            "avatar": agent["avatar"], "mood": agent["mood"],
            "trend": trends.equity_line(_closes_since(db_path, agent["name"], stats["since"]),
                                        agent["starting_balance"], stats["return_pct"], day),
        })
        held += [{"owner": agent["label"], "page": "agents", "what": f"{p['instrument']} × {p['qty']:g}",
                  "value": p["value"], "pnl": p["unrealized"]} for p in book.get("positions", [])]
    return rows, held


def _open_trades(db_path: str, config: dict) -> list[dict]:
    """Yours and the autopilot's first, then the rule bots'."""
    out = []
    for row in payloads.position_rows(db_path, config):
        price = row["current_price"] if row["current_price"] is not None else row["entry_price"]
        out.append({"owner": "Autopilot" if row["opened_by"] == "auto" else "You", "page": "trades",
                    "what": f"{row['ticker']} {row['strike']:g} {row['option_type']} × {row['contracts']}",
                    "value": payloads._num(price * row["contracts"] * 100), "pnl": row["pnl"]})
    for bot in config.get("agents") or []:
        for row in storage.get_strategy_shadow_positions(db_path, bot["name"]):
            if row["status"] != "open":
                continue
            price = row["current_price"] or row["entry_price"]
            out.append({"owner": bot.get("label", bot["name"]), "page": "rulebots",
                        "what": f"{row['ticker']} {row['strike']:g} {row['option_type']} × {row['contracts']}",
                        "value": payloads._num(price * row["contracts"] * 100),
                        "pnl": payloads._num(calculate_pnl(row["entry_price"], price, row["contracts"])[0])})
    for bot in config.get("share_bots") or []:
        for row in share_book.trades(db_path, bot["name"]):
            if row["status"] != "open":
                continue
            latest = storage.get_latest_signal(db_path, row["ticker"])
            price = latest["spot_price"] if latest and latest["spot_price"] else row["entry_price"]
            out.append({"owner": bot.get("label", bot["name"]), "page": "rulebots",
                        "what": f"{'Long' if row['side'] > 0 else 'Short'} {row['shares']} {row['ticker']} shares",
                        "value": payloads._num(price * row["shares"]),
                        "pnl": payloads._num(row["side"] * row["shares"] * (price - row["entry_price"]))})
    return out


def home_payload(db_path: str, config: dict, now: datetime | None = None) -> dict:
    tz = payloads._tz(config)
    now = (now or datetime.now(tz)).astimezone(tz)
    shown = shown_day(config, now)
    day = date.fromisoformat(shown["date"])
    closed = storage.get_closed_positions(db_path)
    auto = [row for row in closed if row["opened_by"] == "auto"]

    bots, held = _ai_agents(db_path, config, day, now.date())
    bots = _rule_bots(db_path, config, tz, day) + bots
    bots.sort(key=lambda bot: (bot["return_pct"] is None, -(bot["return_pct"] or 0.0)))
    return {
        "day": shown,
        "account": {
            "day_pnl": payloads._num(daily_realized_pnl(closed, tz_name=tz.key).get(day, 0.0)),
            "autopilot_day_pnl": payloads._num(daily_realized_pnl(auto, tz_name=tz.key).get(day, 0.0)),
            "trend": trends.running_total(closed, config, now.date()),
        },
        "open": _open_trades(db_path, config) + held,
        "bots": bots,
    }
