"""Payload for the Forum page: one feed of everything the bots say and do.

Three sources, joined here and stored where they always were: the AI agents'
journal entries, the posts from their discussion after the close, and the rule
bots' trades as one-line posts. Replies hang under the journal entry or post that
started the thread, whichever reply they answered."""
from __future__ import annotations

import json
from datetime import datetime, timedelta, timezone

from agents import forum as discussion
from storage import agent_ledger as ledger
from storage import db as storage
from storage import forum as store
from storage import shares as share_book
from webapi import llm_agents, payloads

ACTION_NAMES = {"open": "Bought", "add": "Added", "reduce": "Sold part", "close": "Sold", "no_action": "No trade",
                "note": "Note"}


def _writers(config: dict) -> dict[str, dict]:
    quant = discussion.settings(config).get("quant")
    extra = {"quant": {"name": "quant", "label": quant.get("label", "Quant"), "kind": "Quant",
                       "avatar": llm_agents.avatar_for({**quant, "name": "quant"}, 2)}} if quant else {}
    return {**extra, **{cfg["name"]: {"name": cfg["name"], "label": cfg.get("label", cfg["name"]), "kind": "AI agent",
                          "avatar": llm_agents.avatar_for(cfg, i)}
            for i, cfg in enumerate(a for a in config.get("llm_agents") or [] if a.get("name"))}}


def _entry_kind(entry, orders: list[dict]) -> str:
    """What happened, not what was planned: an open whose order was refused or
    missed its limit bought nothing."""
    done = [o for o in orders if o.get("status") in ("filled", "dry_run")]
    if entry["action"] in ("open", "add", "reduce", "close"):
        if not done:
            return "Tried to buy" if entry["action"] in ("open", "add") else "Tried to sell"
        if all(o["status"] == "dry_run" for o in done):
            return "Practice buy" if entry["action"] in ("open", "add") else "Practice sale"
    return ACTION_NAMES.get(entry["action"], entry["action"])


def _journal_item(e) -> dict:
    orders = json.loads(e["orders_json"]) if e["orders_json"] else []
    return {"id": f"J{e['id']}", "by": e["agent"], "at": e["at"], "kind": _entry_kind(e, orders),
            "quiet": e["action"] == "no_action", "ticker": None if e["ticker"] == "NONE" else e["ticker"], "text": e["thesis"], "evidence": e["evidence"],
            "confidence": e["confidence"], "stop": e["stop"], "target": e["target"], "hold_until": e["hold_until"],
            "orders": [{k: o.get(k) for k in ("status", "side", "qty", "instrument", "price", "rule", "detail")}
                       for o in orders], "replies": []}


def _post_item(p) -> dict:
    return {"id": f"P{p['id']}", "by": p["author"], "at": p["at"], "kind": p["kind"].capitalize(), "quiet": False,
            "ticker": p["ticker"], "text": p["text"], "to": None, "replies": []}


def _trade_item(bot: str, row, what: str, entry: float, exit_: float | None) -> dict:
    text = f"Bought {what} at {entry:.2f}." if row["pnl"] is None else f"{what} at {entry:.2f}, out at {exit_:.2f}."
    return {"id": f"T-{bot}-{row['id']}", "by": bot, "at": row["exit_time"] or row["entry_time"],
            "kind": "Open trade" if row["status"] == "open" else "Closed trade", "quiet": False,
            "ticker": row["ticker"], "text": text, "pnl": payloads._num(row["pnl"]), "replies": []}


def _expiries(db_path: str, agent: str, since: str) -> list[dict]:
    """Options that ran out: the one kind of agent trade with no journal entry."""
    out = []
    for f in ledger.fills(db_path, agent, limit=200):
        if f["side"] != "expire" or f["at"] < since:
            continue
        pos = next((p for p in ledger.closed_positions(db_path, agent, limit=500) if p["id"] == f["position_id"]), None)
        out.append({"id": f"T-{agent}-{f['id']}", "by": agent, "at": f["at"], "kind": "Expired", "quiet": False,
                    "ticker": pos["symbol"] if pos else None,
                    "text": f"{f['qty']:g} × {pos['instrument'] if pos else 'option'} expired, worth {f['price']:.2f}.",
                    "pnl": payloads._num(f["realized"]), "replies": []})
    return out


def _rule_trades(db_path: str, config: dict, since: str) -> tuple[list[dict], dict[str, dict]]:
    items, writers = [], {}
    for bot in config.get("agents") or []:
        control = str(bot.get("follows") or "").startswith("null_")
        writers[bot["name"]] = {"name": bot["name"], "label": bot.get("label", bot["name"]),
                                "kind": "Control" if control else "Rule bot"}
        for row in storage.get_strategy_shadow_positions(db_path, bot["name"]):
            if (row["exit_time"] or row["entry_time"]) >= since:
                items.append(_trade_item(bot["name"], row, f"{row['contracts']} × {row['ticker']} {row['strike']:g} "
                                         f"{row['option_type']}", row["entry_price"], row["exit_price"]))
    for bot in config.get("share_bots") or []:
        writers[bot["name"]] = {"name": bot["name"], "label": bot.get("label", bot["name"]), "kind": "Rule bot"}
        for row in share_book.trades(db_path, bot["name"]):
            if (row["exit_time"] or row["entry_time"]) >= since:
                items.append(_trade_item(bot["name"], row, f"{row['shares']} {row['ticker']} shares"
                                         f"{'' if row['side'] > 0 else ' short'}", row["entry_price"], row["exit_price"]))
    return items, writers


def _threads(entries, posts) -> list[dict]:
    """Journal entries and posts, with every reply under the start of its thread."""
    items = {f"J{e['id']}": _journal_item(e) for e in entries}
    roots, root_of = dict(items), {key: key for key in items}
    for p in posts:                                   # oldest first, so a parent is always known
        item = _post_item(p)
        parent = f"P{p['reply_post']}" if p["reply_post"] else f"J{p['reply_journal']}" if p["reply_journal"] else None
        items[item["id"]] = item
        if parent in items:
            root_of[item["id"]] = root_of[parent]
            item["to"] = items[parent]["by"]
            roots[root_of[parent]]["replies"].append(item)
        else:
            root_of[item["id"]] = item["id"]
            roots[item["id"]] = item
    return list(roots.values())


def forum_payload(db_path: str, config: dict, days: int = 7, now: datetime | None = None) -> dict:
    now = now or datetime.now(timezone.utc)
    since = (now - timedelta(days=days)).astimezone(timezone.utc)
    posts = store.posts(db_path, since.astimezone(payloads._tz(config)).date().isoformat())
    answered = {p["reply_journal"] for p in posts if p["reply_journal"]}
    writers = _writers(config)
    entries = [e for e in store.journal_entries(db_path, since.isoformat(), answered) if e["agent"] in writers]
    trades, rule_writers = _rule_trades(db_path, config, since.isoformat())
    trades += [t for name in writers if name != "quant" for t in _expiries(db_path, name, since.isoformat())]
    threads = _threads(entries, posts) + trades
    for t in threads:
        t["last"] = max([t["at"]] + [r["at"] for r in t["replies"]])
        t["quiet"] = t["quiet"] and not t["replies"]
    threads.sort(key=lambda t: t["last"], reverse=True)
    cfg = discussion.settings(config)
    return {"days": days, "threads": threads, "writers": {**rule_writers, **writers},
            "discussion": {"enabled": bool(cfg.get("enabled")), "minutes_after_close": cfg.get("minutes_after_close", 30),
                           "quant": bool((cfg.get("quant") or {}).get("enabled")), "last": store.last_discussion(db_path)}}
