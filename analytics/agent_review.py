"""The reviews of LLM_AGENT_RULES.md, computed from the agents' own books.

Nothing here decides anything: it prints what the rules say, the owner acts.
Run it with agent_review.py. The numbers below are the approved ones; changing
them is a new version of the rules.
"""
from __future__ import annotations

import json
import math
import sqlite3
from collections import defaultdict
from datetime import date, datetime, timedelta
from pathlib import Path
from zoneinfo import ZoneInfo

from storage import agent_ledger as ledger
from storage import db as storage

ET = ZoneInfo("America/New_York")
HEALTH_WEEKS, FIRST_WEEKS, FINAL_WEEKS = 4, 13, 26
MIN_CLUSTERS = 20
T_BAR = 2.0
MAX_DRAWDOWN = 0.30
FREE_AGENTS = 7                 # beyond this many ever started, the bar rises
GATE1_OK_SHARE = 0.9


def _rows(path: str | Path, sql: str, args=()) -> list[sqlite3.Row]:
    with storage.connect(path) as conn:
        return conn.execute(sql, args).fetchall()


def _day(iso: str) -> date:
    return datetime.fromisoformat(iso).astimezone(ET).date()


# --- trades and their controls ---------------------------------------------------

def _intrinsic(option_type: str, strike: float, spot: float) -> float:
    return max(0.0, spot - strike if option_type == "call" else strike - spot)


def _spy_control(pos, fills) -> float | None:
    """P&L of SPY held with the same dollar exposure (signed delta dollars for
    an option), reduced in step with the position."""
    shares = cost = total = 0.0
    held = 0
    for f, c in fills:
        spy = c.get("spy")
        if not spy:
            return None
        if f["side"] == "buy":
            delta = 1.0 if pos["asset"] == "stock" else c.get("delta")
            if not delta or not c.get("spot"):
                return None
            n = delta * f["qty"] * pos["multiplier"] * c["spot"] / spy
            shares, cost, held = shares + n, cost + n * spy, held + f["qty"]
        else:
            part = f["qty"] / held
            total += part * (shares * spy - cost)
            shares, cost, held = shares * (1 - part), cost * (1 - part), held - f["qty"]
    return total


def _coin_control(pos, fills) -> float | None:
    """P&L of owning half the call and half the put at the same strike, bought,
    sold and charged alongside: what a coin flip earns on average."""
    cash = 0.0
    for f, c in fills:
        if f["side"] == "buy":
            other = c.get("other_ask")
        elif f["side"] == "expire":
            other = None if c.get("spot") is None else _intrinsic(
                "put" if pos["option_type"] == "call" else "call", pos["strike"], c["spot"])
        else:
            other = c.get("other_bid")
        if other is None:
            return None
        sign = -1 if f["side"] == "buy" else 1
        cash += sign * (f["price"] + other) / 2 * f["qty"] * pos["multiplier"] - f["fees"]
    return cash


def load_trades(path: str | Path, agent: str, control: str, as_of: date | None = None) -> list[dict]:
    """The agent's closed trades, oldest first. A call and a put on one symbol
    under one journal entry are one trade. A trade whose control data is missing
    has excess_pct None."""
    fills_of = defaultdict(list)
    for f in _rows(path, "SELECT * FROM agent_fills WHERE agent = ? ORDER BY id", (agent,)):
        fills_of[f["position_id"]].append((f, json.loads(f["context_json"]) if f["context_json"] else {}))
    groups = defaultdict(list)
    for p in _rows(path, "SELECT * FROM agent_positions WHERE agent = ? ORDER BY id", (agent,)):
        if fills_of[p["id"]]:
            jid = fills_of[p["id"]][0][0]["journal_id"]
            groups[(jid, p["symbol"]) if jid else ("position", p["id"])].append(p)
    trades = []
    for legs in groups.values():
        straddle = {p["option_type"] for p in legs} >= {"call", "put"}
        for part in ([legs] if straddle else [[p] for p in legs]):
            trade = _trade(part, fills_of, control, straddle)
            if trade and (as_of is None or trade["closed"] <= as_of):
                trades.append(trade)
    return sorted(trades, key=lambda t: t["opened_at"])


def _trade(legs, fills_of, control, straddle) -> dict | None:
    if any(p["status"] != "closed" for p in legs):
        return None
    first = min((fills_of[p["id"]][0] for p in legs), key=lambda fc: fc[0]["id"])
    opened_at, equity = first[0]["at"], first[1].get("equity")
    closed = max(_day(fills_of[p["id"]][-1][0]["at"]) for p in legs)
    pnl = sum(p["realized_pnl"] for p in legs)
    if control == "coin":
        parts = [_coin_control(p, fills_of[p["id"]]) for p in legs]
    elif control == "event" and straddle:
        parts = [0.0]
    else:
        parts = [_spy_control(p, fills_of[p["id"]]) for p in legs]
    base = None if None in parts else sum(parts)
    opened = _day(opened_at)
    iso = opened.isocalendar()
    pct = lambda x: None if x is None or not equity else 100 * x / equity  # noqa: E731
    return {"what": " + ".join(p["instrument"] for p in legs), "opened_at": opened_at, "opened": opened,
            "closed": closed, "pnl": pnl, "pnl_pct": pct(pnl), "control_pct": pct(base),
            "excess_pct": pct(None if base is None else pnl - base),
            "cluster": opened.isoformat() if control == "coin" else f"{iso.year}-W{iso.week:02d}"}


# --- statistics --------------------------------------------------------------------

def stats(trades: list[dict]) -> dict:
    """Cluster statistics of the excess, and the net profit of every trade."""
    sums = defaultdict(float)
    for t in trades:
        if t["excess_pct"] is not None:
            sums[t["cluster"]] += t["excess_pct"]
    x = list(sums.values())
    n = len(x)
    mean = sum(x) / n if n else None
    tstat = without = None
    if n >= 2:
        sd = math.sqrt(sum((v - mean) ** 2 for v in x) / (n - 1))
        tstat = mean / (sd / math.sqrt(n)) if sd else (math.copysign(math.inf, mean) if mean else 0.0)
        without = (sum(x) - max(x)) / (n - 1)
    return {"trades": len(trades), "clusters": n, "mean": mean, "t": tstat, "mean_without_best": without,
            "net": sum(t["pnl"] for t in trades), "unscored": sum(t["excess_pct"] is None for t in trades)}


def max_drawdown(equities: list[float], start_balance: float) -> float:
    peak, worst = start_balance, 0.0
    for e in equities:
        peak = max(peak, e)
        worst = max(worst, 1 - e / peak)
    return worst


def bar(k: int) -> float:
    """The t a candidate needs, with k agents or versions ever run on paper."""
    return T_BAR if k <= FREE_AGENTS else max(T_BAR, math.sqrt(2 * math.log(k)))


# --- verdicts ------------------------------------------------------------------------

def review_dates(start: date) -> dict[str, date]:
    return {"health": start + timedelta(weeks=HEALTH_WEEKS), "first": start + timedelta(weeks=FIRST_WEEKS),
            "final": start + timedelta(weeks=FINAL_WEEKS)}


def candidate(s: dict, drawdown: float, t_bar: float) -> list[str]:
    """The candidate conditions that fail; empty means it is one."""
    failed = []
    if s["clusters"] < MIN_CLUSTERS:
        failed.append(f"{s['clusters']} of {MIN_CLUSTERS} clusters")
    if (s["mean"] or 0) <= 0:
        failed.append("mean excess not above zero")
    if s["t"] is None or s["t"] < t_bar:
        failed.append(f"t below {t_bar:.2f}")
    if (s["mean_without_best"] or 0) <= 0:
        failed.append("not above zero without its best cluster")
    if s["net"] <= 0:
        failed.append("net profit not above zero")
    if drawdown > MAX_DRAWDOWN + 1e-9:
        failed.append("past the drawdown limit")
    return failed


def verdict(trades: list[dict], *, start: date, as_of: date, drawdown: float, k: int) -> dict:
    """What the rules say on `as_of`. trades: every closed trade so far."""
    dates, t_bar = review_dates(start), bar(k)
    trades = [t for t in trades if t["closed"] <= as_of]
    s = stats(trades)
    failed = candidate(s, drawdown, t_bar)
    out = {"stats": s, "failed": failed, "bar": t_bar}
    if drawdown > MAX_DRAWDOWN + 1e-9:
        return {**out, "verdict": "retire", "why": "past the 30% drawdown"}
    if as_of < dates["first"]:
        return {**out, "verdict": "health review only", "why": f"first verdict on {dates['first']}"}
    if s["clusters"] >= MIN_CLUSTERS and s["mean"] < 0 and s["t"] <= -T_BAR:
        return {**out, "verdict": "retire", "why": f"excess below zero, t {s['t']:.2f}"}
    if not failed and _confirmed(trades, dates, as_of, t_bar):
        return {**out, "verdict": "confirmed", "why": "passed twice"}
    if as_of >= dates["final"]:
        if s["clusters"] < MIN_CLUSTERS:
            return {**out, "verdict": "not enough data", "why": f"{s['clusters']} of {MIN_CLUSTERS} clusters"}
        return {**out, "verdict": "retire", "why": "not confirmed by the final verdict"}
    if failed:
        return {**out, "verdict": "carry on", "why": "; ".join(failed)}
    return {**out, "verdict": "candidate", "why": f"needs {MIN_CLUSTERS} new clusters and a second pass"}


def _confirmed(trades, dates, as_of, t_bar) -> bool:
    """A candidate at the first verdict, and again now with enough new trades.
    (The drawdown only grows, so passing it now means it passed then.)"""
    if as_of <= dates["first"]:
        return False
    then = [t for t in trades if t["closed"] <= dates["first"]]
    if candidate(stats(then), 0.0, t_bar):
        return False
    new = stats([t for t in trades if t["opened"] > dates["first"]])
    return new["clusters"] >= MIN_CLUSTERS and new["mean"] > 0


# --- what the database holds ------------------------------------------------------------

def paper_start(path: str | Path, agent: str) -> date | None:
    row = _rows(path, "SELECT MIN(started_at) AS t FROM agent_runs WHERE agent = ? AND mode = 'live'", (agent,))[0]
    return _day(row["t"]) if row["t"] else None


def agents_ever(path: str | Path) -> int:
    return _rows(path, "SELECT COUNT(DISTINCT agent) AS n FROM agent_runs WHERE mode = 'live'")[0]["n"]


def account_return(path: str | Path, agent: str, start: date, as_of: date, start_balance: float) -> dict:
    """The whole account and SPY over the same closes, from the last close
    before the first paper day."""
    rows = [r for r in ledger.closes(path, agent) if r["date"] <= as_of.isoformat()]
    before = [r for r in rows if r["date"] < start.isoformat()]
    during = [r for r in rows if r["date"] >= start.isoformat()]
    if not during:
        return {"agent_pct": None, "spy_pct": None, "drawdown": 0.0, "days": 0, "stale": 0}
    base = before[-1]["equity"] if before else start_balance
    spy0, spy1 = (before[-1] if before else during[0])["spy"], during[-1]["spy"]
    return {"agent_pct": 100 * (during[-1]["equity"] / base - 1),
            "spy_pct": 100 * (spy1 / spy0 - 1) if spy0 and spy1 else None,
            "drawdown": max_drawdown([r["equity"] for r in during], base),
            "days": len(during), "stale": sum(r["stale_marks"] > 0 for r in during)}


def coin_return(path: str | Path, config: dict, start: date, as_of: date) -> float | None:
    """agent_coin's return over the same days, on its own starting balance."""
    cfg = next((a for a in config.get("agents") or [] if a.get("name") == "agent_coin"), None)
    if cfg is None:
        return None
    balance = cfg.get("starting_balance", config.get("account", {}).get("starting_balance", 10000))
    pnl = [r["pnl"] for r in storage.get_strategy_shadow_positions(path, "agent_coin")
           if r["status"] == "closed" and r["pnl"] is not None and start <= _day(r["exit_time"]) <= as_of]
    return 100 * sum(pnl) / balance


def _pct(x, digits=1) -> str:
    return "n/a" if x is None else f"{x:+.{digits}f}%"


def report(path: str | Path, config: dict, as_of: date) -> str:
    k = agents_ever(path)
    lines = [f"LLM agents, review as of {as_of} (agents ever on paper: {k}, t bar {bar(k):.2f})"]
    for cfg in config.get("llm_agents") or []:
        name, start = cfg["name"], paper_start(path, cfg["name"])
        if start is None or start > as_of:
            lines.append(f"\n{name}: not on paper yet")
            continue
        acct = account_return(path, name, start, as_of, cfg.get("starting_balance", 5000))
        trades = load_trades(path, name, cfg.get("control", "spy"), as_of)
        v = verdict(trades, start=start, as_of=as_of, drawdown=acct["drawdown"], k=k)
        s = v["stats"]
        lines += [f"\n{name}: {v['verdict']} ({v['why']})",
                  f"  since {start}: account {_pct(acct['agent_pct'])}, SPY {_pct(acct['spy_pct'])}, "
                  f"agent_coin {_pct(coin_return(path, config, start, as_of))}, "
                  f"worst drawdown {100 * acct['drawdown']:.1f}%",
                  f"  {s['trades']} closed trades in {s['clusters']} clusters, net {s['net']:+.2f}, mean excess "
                  f"{_pct(s['mean'], 2)} per cluster, t {'n/a' if s['t'] is None else format(s['t'], '.2f')}"]
        if s["unscored"]:
            lines.append(f"  WARNING: {s['unscored']} trade(s) have no control data and are not scored")
        if acct["stale"]:
            lines.append(f"  note: {acct['stale']} of {acct['days']} closes used a stale price")
    return "\n".join(lines)


# --- gate 1 ---------------------------------------------------------------------------------

def _slots(config: dict, cfg: dict, start: date, end: date) -> list[datetime]:
    hours = config.get("market_hours", {})
    holidays, halves = set(config.get("market_holidays", [])), set(config.get("market_half_days", []))
    times = cfg.get("at") or config.get("llm_schedule", {}).get("default", [])
    out, day = [], start
    while day <= end:
        if day.weekday() < 5 and day.isoformat() not in holidays:
            close = "13:00" if day.isoformat() in halves else hours.get("close", "16:00")
            for t in times:
                if t <= close:
                    out.append(datetime.combine(day, datetime.strptime(t, "%H:%M").time(), ET))
        day += timedelta(days=1)
    return sorted(out)


def gate1(path: str | Path, config: dict, cfg: dict, start: date, end: date) -> dict:
    """The practice-week checks a program can make, and the dry orders for the
    ones it can't (does each follow the persona, is each fact true)."""
    slots = _slots(config, cfg, start, end)
    runs = [r for r in _rows(path, "SELECT * FROM agent_runs WHERE agent = ? ORDER BY id", (cfg["name"],))
            if start <= _day(r["started_at"]) <= end]
    done = 0
    for i, slot in enumerate(slots):
        same_day_next = slots[i + 1] if i + 1 < len(slots) and slots[i + 1].date() == slot.date() else None
        until = same_day_next or slot.replace(hour=23, minute=59)
        done += any(r["status"] == "ok" and slot <= datetime.fromisoformat(r["started_at"]).astimezone(ET) < until
                    for r in runs)
    tokens = defaultdict(int)
    for r in runs:
        tokens[_day(r["started_at"])] += (r["tokens_in"] or 0) + (r["tokens_out"] or 0)
    top, cap = max(tokens.values(), default=0), cfg.get("max_tokens_per_day")
    orders = []
    for e in _rows(path, "SELECT * FROM agent_journal WHERE agent = ? ORDER BY id", (cfg["name"],)):
        if not start <= _day(e["at"]) <= end and e["run_id"] not in {r["id"] for r in runs}:
            continue
        for o in json.loads(e["orders_json"]) if e["orders_json"] else []:
            if o.get("status") in ("dry_run", "filled"):
                orders.append({**o, "at": e["at"], "thesis": e["thesis"], "evidence": e["evidence"],
                               "stop": e["stop"], "target": e["target"], "hold_until": e["hold_until"]})
    return {"agent": cfg["name"], "scheduled": len(slots), "ok": done,
            "wake_ups_pass": bool(slots) and done >= GATE1_OK_SHARE * len(slots),
            "max_tokens": top, "cap": cap, "tokens_pass": not cap or top <= cap, "orders": orders,
            "blind": [r["started_at"] for r in runs if r["status"] == "ok" and r["lookups"] == 0]}


def gate1_report(path: str | Path, config: dict, start: date, end: date) -> str:
    lines = [f"Gate 1, practice {start} to {end}"]
    for cfg in config.get("llm_agents") or []:
        g = gate1(path, config, cfg, start, end)
        lines.append(f"\n{g['agent']}: wake-ups {g['ok']} of {g['scheduled']} "
                     f"{'PASS' if g['wake_ups_pass'] else 'FAIL'}; tokens, worst day {g['max_tokens']:,}"
                     f" of {g['cap'] or 0:,} {'PASS' if g['tokens_pass'] else 'FAIL'}; "
                     f"{len(g['orders'])} dry order(s) to check by hand")
        if g["blind"]:
            at = ", ".join(f"{datetime.fromisoformat(t).astimezone(ET):%Y-%m-%d %H:%M}" for t in g["blind"])
            lines.append(f"  NOTE: {len(g['blind'])} wake-up(s) looked nothing up: {at}")
        for o in g["orders"]:
            lines += [f"  {o['at'][:16]} {o.get('side')} {o.get('qty')} {o.get('instrument')} at {o.get('price')}, "
                      f"stop {o['stop']}, target {o['target']}, hold until {o['hold_until']}",
                      f"    thesis: {o['thesis']}", f"    evidence: {o['evidence']}"]
    return "\n".join(lines)
