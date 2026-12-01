"""Exits that don't wait for an agent to wake up.

Every open/add carries a stop in the agent's journal, but an agent only looks
at it 2 to 4 times a day. The agent runner calls check_exits every minute
instead (LLM_AGENT_RULES.md, "Build first" 3):

- a position whose stop is hit is sold;
- an agent with `flat_by_minutes` sells everything that close to the bell.

What a stop refers to follows from its size: on a share it is the share price;
on an option it is whichever it is nearer to, the premium paid or the share
price at entry. A call and a put bought under one journal entry are a straddle:
stopped on the two premiums together, never one leg alone, and a share-price
stop means nothing for it. A stop on the wrong side of the entry price would
sell at once, so it is ignored.

Sales go through the same door as the agent's own (service.submit), are written
in its journal, and are retried every minute until they fill.
"""
from __future__ import annotations

import json
import logging
import math

from broker import service
from broker.models import OrderRequest
from storage import agent_journal as journal
from storage import agent_ledger as ledger

log = logging.getLogger("agents")
MARKETABLE = 0.01        # an option sell needs a limit; this one takes any bid


def stop_kind(stop: float, premium: float, spot: float) -> str:
    """'premium' or 'spot': which of the two the stop is nearer to, in ratio."""
    near = lambda ref: abs(math.log(stop / ref))  # noqa: E731
    return "premium" if near(premium) < near(spot) else "spot"


def _entry(db_path: str, position) -> dict:
    """The position's opening journal entry, its current stop (the latest buy's)
    and the share price at its first buy."""
    buys = [f for f in ledger.position_fills(db_path, position["id"]) if f["side"] == "buy"]
    stop = None
    for f in buys:
        entry = journal.get_entry(db_path, f["journal_id"]) if f["journal_id"] else None
        if entry is not None and entry["stop"]:
            stop = float(entry["stop"])
    ctx = json.loads(buys[0]["context_json"]) if buys and buys[0]["context_json"] else {}
    return {"pos": position, "stop": stop, "spot": ctx.get("spot"),
            "journal_id": buys[0]["journal_id"] if buys else None}


def _single_hit(e: dict, spot_of, mark) -> str | None:
    p, stop = e["pos"], e["stop"]
    if p["asset"] == "stock":
        price = spot_of(p["symbol"])
        hit = price and stop < p["avg_cost"] and price <= stop
        return f"stop {stop:g} hit: {p['symbol']} at {price:g}" if hit else None
    entry_spot = e["spot"] or spot_of(p["symbol"])
    if not entry_spot:
        return None
    if stop_kind(stop, p["avg_cost"], entry_spot) == "premium":
        bid = mark(p)
        hit = bid and stop < p["avg_cost"] and bid <= stop
        return f"stop {stop:g} hit: premium at {bid:g}" if hit else None
    spot = spot_of(p["symbol"])
    if not spot:
        return None
    hit = (spot <= stop < entry_spot) if p["option_type"] == "call" else (spot >= stop > entry_spot)
    return f"stop {stop:g} hit: {p['symbol']} at {spot:g}" if hit else None


def _straddle_hit(legs: list[dict], spot_of, mark) -> str | None:
    stop = next((e["stop"] for e in legs if e["stop"]), None)
    entry_spot = legs[0]["spot"] or spot_of(legs[0]["pos"]["symbol"])
    paid = sum(e["pos"]["avg_cost"] for e in legs)
    if not stop or not entry_spot or stop_kind(stop, paid, entry_spot) != "premium":
        return None
    bids = [mark(e["pos"]) for e in legs]
    if not all(bids):
        return None
    worth = sum(bids)
    return f"stop {stop:g} hit: both premiums at {worth:g}" if stop < paid and worth <= stop else None


def _due(db_path: str, agent_cfg: dict, market, spot_of, mark) -> list[tuple]:
    """(position, why) for everything this agent should be out of now."""
    positions = ledger.open_positions(db_path, agent_cfg["name"])
    flat_by = agent_cfg.get("flat_by_minutes")
    if flat_by is not None and market.minutes_to_close <= flat_by:
        return [(p, f"flat before the bell ({market.minutes_to_close:.0f} min to the close)") for p in positions]
    entries = [_entry(db_path, p) for p in positions]
    groups: dict = {}
    for e in entries:
        groups.setdefault((e["journal_id"], e["pos"]["symbol"]) if e["journal_id"] else ("p", e["pos"]["id"]),
                          []).append(e)
    out = []
    for legs in groups.values():
        if {e["pos"]["option_type"] for e in legs} >= {"call", "put"}:
            why = _straddle_hit(legs, spot_of, mark)
            out += [(e["pos"], why) for e in legs if why]
            continue
        for e in legs:
            why = _single_hit(e, spot_of, mark) if e["stop"] else None
            if why:
                out.append((e["pos"], why))
    return out


def check_exits(db_path: str, config: dict, agents: list[dict], market=None, venue=None, spot_of=None) -> list[dict]:
    """Sell what is due, for every agent (also one switched off). Returns the
    sales that filled; never raises for one agent's trouble."""
    market = market or service.market_state(config)
    if not market.open:
        return []
    if spot_of is None:
        from data.market_data import get_current_price as spot_of
    done = []
    for cfg in agents:
        try:
            if not ledger.open_positions(db_path, cfg["name"]):
                continue
            mark = (venue or service.SimVenue(config)).mark
            for p, why in _due(db_path, cfg, market, spot_of, mark):
                result = _sell(db_path, config, cfg, p, why, market, venue)
                if result["status"] == "filled":
                    done.append({"agent": cfg["name"], **result})
        except Exception:  # noqa: BLE001 - the next agent's stops still count
            log.exception("exit check for %s failed", cfg.get("name"))
    return done


def _sell(db_path, config, cfg, p, why, market, venue) -> dict:
    order = OrderRequest(agent=cfg["name"], symbol=p["symbol"], side="sell", qty=p["qty"], asset=p["asset"],
                         option_type=p["option_type"], strike=p["strike"], expiration=p["expiration"],
                         limit_price=MARKETABLE if p["asset"] == "option" else None, reason=f"[runner] {why}")
    result = service.submit(db_path, config, order, cfg, venue=venue, market=market, record_rejections=False)
    if result["status"] == "filled":
        entry = journal.add_entry(db_path, cfg["name"], None, "close",
                                  f"[Sold by the runner, not by you] {p['instrument']}: {why}.", ticker=p["symbol"])
        journal.attach_order(db_path, entry, result)
        log.info("%s: runner sold %s: %s", cfg["name"], p["instrument"], why)
    return result
