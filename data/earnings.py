"""Upcoming earnings for big companies beyond the watchlist, from Nasdaq's
public earnings calendar (no key). Used by the calendar digest card so the
event trader doesn't have to web-search for the week's reports."""
from __future__ import annotations

URL = "https://api.nasdaq.com/api/calendar/earnings?date={day}"
HEADERS = {"User-Agent": "Mozilla/5.0 (0DTE research tool)", "Accept": "application/json"}
TIMES = {"time-pre-market": "before open", "time-after-hours": "after close"}


def _cap(text: str | None) -> float:
    try:
        return float((text or "").replace("$", "").replace(",", "") or 0)
    except ValueError:
        return 0.0


def parse(payload: dict, min_cap: float) -> list[dict]:
    rows = ((payload or {}).get("data") or {}).get("rows") or []
    out = [{"symbol": r.get("symbol"), "name": r.get("name"), "market_cap": _cap(r.get("marketCap")),
            "when": TIMES.get(r.get("time"), "time not given"), "eps_forecast": r.get("epsForecast")}
           for r in rows if r.get("symbol")]
    return sorted((r for r in out if r["market_cap"] >= min_cap), key=lambda r: -r["market_cap"])


def big_earnings(day: str, min_cap: float = 20e9, timeout: float = 15) -> list[dict]:
    """Companies of at least `min_cap` dollars reporting on `day` (YYYY-MM-DD),
    largest first; [] on any problem."""
    import requests
    try:
        resp = requests.get(URL.format(day=day), headers=HEADERS, timeout=timeout)
        resp.raise_for_status()
        return parse(resp.json(), min_cap)
    except Exception:  # noqa: BLE001 - a missing calendar just means a thinner card
        return []
