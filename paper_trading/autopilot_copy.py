"""An autopilot copy (config `agents`, `copy_of: autopilot`): the autopilot's own
decision and exits, on another ticker's same-day options and its own money.

It reads the autopilot's signal for `signal_from` (QQQ) and buys `ticker` (TQQQ).
Every rule comes from the `autopilot` and `exit_rules` settings, so the two can't
drift apart; only the money, the ticker and the on/off switch are its own.
Its trades are rows of the lab table under its name. No I/O here: worker.py runs
it, and the web API asks the same decide() what it would do.
"""
from datetime import datetime
from zoneinfo import ZoneInfo

from paper_trading.engine import AutoIntent, explain_auto_decision, session_start_equity
from paper_trading.models import Position
from paper_trading.shadow import agent_book

QUOTE_LEAD_MINUTES = 5          # start reading the chain this long before the window opens


def copies(config: dict) -> list[dict]:
    return [a for a in config.get("agents") or [] if a.get("copy_of") == "autopilot" and a.get("name")]


def rules(config: dict, copy: dict) -> dict:
    """The autopilot's settings with the copy's own sizing on top."""
    own = {k: copy[k] for k in ("risk_per_trade_pct", "daily_loss_limit_pct") if k in copy}
    return {**config.get("autopilot", {}), **own}


def _as_auto(row) -> dict:
    return {**dict(row), "opened_by": "auto", "cost_basis": row["entry_price"] * row["contracts"] * 100}


def position(row, config: dict, copy: dict) -> Position:
    ap = rules(config, copy)
    return Position(
        id=row["id"], ticker=row["ticker"], option_type=row["option_type"], strike=row["strike"],
        expiration=row["expiration"], contracts=row["contracts"], entry_price=row["entry_price"],
        cost_basis=row["entry_price"] * row["contracts"] * 100, entry_composite_score=0.0,
        status=row["status"], current_price=row["current_price"], max_price=row["max_price"],
        profit_target_pct=ap.get("profit_target_pct", 50), stop_loss_pct=ap.get("stop_loss_pct", -35),
        opened_by="auto")


def traded_today(rows: list, now: datetime, tz: ZoneInfo) -> bool:
    today = now.astimezone(tz).date()
    return any(datetime.fromisoformat(r["entry_time"]).astimezone(tz).date() == today for r in rows)


def wants_chain(rows: list, config: dict, copy: dict, minutes_since_open: float, now: datetime,
                tz: ZoneInfo) -> bool:
    """Whether this cycle needs the ticker's options at all: something is held, or
    the entry window is near and today's trade is still to come."""
    if any(r["status"] == "open" for r in rows):
        return True
    ap = rules(config, copy)
    if ap.get("tactic", "continuous") == "opening_range":
        start, end = ap.get("decision_start_minutes", 30), ap.get("decision_end_minutes", 90)
        if not start - QUOTE_LEAD_MINUTES <= minutes_since_open <= end:
            return False
        return not traded_today(rows, now, tz)      # one entry per ticker and session
    return True


def decide(copy: dict, config: dict, rows: list, *, direction: str, confidence_pct: float,
           gamma_regime: str | None, minutes_since_open: float, minutes_to_close: float,
           minutes_to_catalyst: float | None, now: datetime, tz: ZoneInfo, enabled: bool,
           stand_down: str | None, entry_price: float | None) -> AutoIntent:
    """The autopilot's decision for this copy, on its own book."""
    start = copy.get("starting_balance", config.get("account", {}).get("starting_balance", 10000))
    cash = agent_book(rows, start, now.astimezone(tz).date(), tz)["cash"]
    mine = [_as_auto(r) for r in rows]
    held = [r for r in mine if r["status"] == "open"]
    closed = [r for r in mine if r["status"] != "open"]
    return explain_auto_decision(
        ticker=copy["ticker"], direction=direction, confidence_pct=confidence_pct,
        minutes_since_open=minutes_since_open, minutes_to_close=minutes_to_close,
        open_rows=held, closed_rows=closed, autopilot_cfg=rules(config, copy),
        loss_limit_base=session_start_equity(cash, held, closed, now, tz.key), now=now, tz_name=tz.key,
        minutes_to_catalyst=minutes_to_catalyst, gamma_regime=gamma_regime,
        stand_down_reason=None if enabled and not stand_down else stand_down or "switched off",
        balance=cash, entry_price=entry_price)
