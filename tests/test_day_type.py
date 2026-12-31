"""analytics/day_type.py: nothing from the future, and the setups do what the spec says."""
import numpy as np

from analytics import day_type as dt


def _days(n=60, seed=1):
    rng = np.random.default_rng(seed)
    c = 100 * np.exp(np.cumsum(rng.normal(0, 4e-4, n * 390))).reshape(n, 390)
    o = np.concatenate([[100.0], c.ravel()[:-1]]).reshape(n, 390)
    w = np.abs(rng.normal(0, 0.02, (n, 390)))
    days = np.array([str(np.datetime64("2024-01-01") + i) for i in range(n)])
    return {"days": days, "o": o, "h": np.maximum(o, c) + w, "l": np.minimum(o, c) - w, "c": c,
            "v": rng.integers(100, 1000, (n, 390)).astype(float), "complete": np.ones(n, bool)}


def _pre(d, n=330):
    k = len(d["days"])
    c = np.repeat(d["o"][:, :1], n, axis=1) * (1 + np.random.default_rng(2).normal(0, 1e-3, (k, n)))
    return {"days": d["days"], "o": c, "h": c + .05, "l": c - .05, "c": c, "seen": np.ones((k, n), bool)}


def _scramble(d, day, m):
    e = {k: v.copy() for k, v in d.items()}
    for k in "ohlc":
        e[k][day, m:] *= 1.05
        e[k][day + 1:] *= 0.9
    e["v"][day, m:] *= 7
    return e


def test_inputs_never_see_the_future():
    d = _days()
    vix = {str(np.datetime64("2023-11-01") + i): 15 + i % 7 for i in range(130)}
    ev = {"fomc": set(), "cpi": set(), "jobs": set()}
    pre = _pre(d)
    for m in (30, 60):
        a = dt.features(d, pre, vix, ev)[m]
        b = dt.features(_scramble(d, 50, m), pre, vix, ev)[m]
        cols = [c for c in a if c.startswith("x_")] + ["med"]
        row = a.index[a["day"] == d["days"][50]][0]
        np.testing.assert_allclose(a.loc[row, cols].astype(float), b.loc[row, cols].astype(float))


def test_entries_never_see_the_future():
    d = _days()
    for setup, k in dt.SETUPS:
        for ex in dt.EXITS:
            full = dt.find_trades(d, setup, k, ex)
            assert full
            cut = dt.find_trades(_scramble(d, 50, 200), setup, k, ex)
            early = lambda ts: [t[:3] for t in ts if t[0] == 50 and t[2] <= 200]   # noqa: E731
            assert early(full) == early(cut)
            for i, _, m, leave in full:
                assert dt.FIRST_ENTRY <= m <= dt.LAST_ENTRY and m < leave <= dt.FLAT


def test_vwap_bounce_is_a_call_with_two_to_one_exit():
    c = np.full(390, 101.0)
    c[0] = 100.0
    d = {"days": np.array(["2024-03-01"]), "complete": np.array([True]), "v": np.ones((1, 390))}
    d["v"][0, 0] = 200.0                       # holds VWAP near 100.1-100.3
    d["o"], d["c"], d["h"], d["l"] = (c[None].copy() for _ in range(4))
    d["l"][0, 37] = 100.0                      # the 10:05 bar dips to VWAP and closes above
    d["c"][0, 50:] = 104.0
    trades = dt.find_trades(d, "VWAP", 5, "2R")
    assert trades[0] == (0, 1, 40, 51)         # bought at 10:10, target seen at the close of minute 50


def test_option_return_charges_spread_and_fees():
    bars = np.full(390, np.nan)
    bars[40], bars[62] = 1.00, 1.50
    assert abs(dt.option_return(bars, 40, 60, 0.01) - ((1.49 - 1.01) * 100 - 2.10) / 101 * 100) < 1e-9
    assert dt.option_return(bars, 100, 120, 0.01) is None


def test_drawdown_and_auc():
    assert dt.drawdown(np.array([1.0, -2.0, -1.0, 5.0])) == 3.0
    assert dt.auc([0, 0, 1, 1], [.1, .2, .3, .4]) == 1.0
