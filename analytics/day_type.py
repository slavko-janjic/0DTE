"""Trend or chop, two setups that depend on it, move size and sizing.

Carries out docs/superpowers/specs/2026-12-31-day-type-design.md; read that first.

    python -m analytics.day_type <arrays> estimate|setups|size|sizing [--db COPY]

<arrays> comes from analytics/day_type_prep.py. Minutes count from 09:30; a
decision at moment m has seen the bars 0..m-1 and trades in minute m.
"""
import argparse
import math
import pickle
import sqlite3
from pathlib import Path
from zoneinfo import ZoneInfo

import numpy as np
import pandas as pd

TICKERS = ("SPY", "QQQ")
END = "2026-12-09"
OPTIONS_FROM = "2024-02-16"
LOOKBACK = 20
TREND = 0.6
FIRST_TEST_YEAR = 2018
PERIODS = ((2018, 2020), (2021, 2023), (2024, 2026))
OPTION_YEARS = (2024, 2025, 2026)
BAR_SIX = 2.39
BAR_PASS = 3.06
BAR_PROMISING = 2.23
HALF_SPREAD = {"SPY": 0.005, "QQQ": 0.01}
FEES = 2.10
FIRST_ENTRY, LAST_ENTRY, FLAT = 30, 330, 360
GRACE = 5
MAX_TRADES = 3
MIN_RISK = 0.0005
MOSTLY = 0.70
WILD, WILD_SIZE, WILD_STOP = 1.25, 0.7, -50
SETUPS = (("EMA5", 5), ("EMA10", 10), ("VWAP", 5))
EXITS = ("2R", "ride")


# --- statistics ----------------------------------------------------------------------------

def tstat(x) -> float:
    x = np.asarray(x, float)
    return float(x.mean() / (x.std(ddof=1) / math.sqrt(len(x)))) if len(x) > 2 and x.std() > 0 else 0.0


def welch(a, b) -> float:
    a, b = np.asarray(a, float), np.asarray(b, float)
    if len(a) < 3 or len(b) < 3:
        return 0.0
    return float((a.mean() - b.mean()) / math.sqrt(a.var(ddof=1) / len(a) + b.var(ddof=1) / len(b)))


def auc(y, p) -> float:
    r = pd.Series(p).rank().to_numpy()
    y = np.asarray(y, bool)
    n1, n0 = y.sum(), (~y).sum()
    return float((r[y].sum() - n1 * (n1 + 1) / 2) / (n1 * n0)) if n1 and n0 else 0.5


def ridge_logit(x, y, penalty=1.0):
    """Coefficients (intercept first, unpenalized), by Newton's method."""
    a = np.column_stack([np.ones(len(x)), x])
    pen = np.diag([0.0] + [penalty] * x.shape[1])
    b = np.zeros(a.shape[1])
    for _ in range(50):
        p = 1 / (1 + np.exp(-a @ b))
        step = np.linalg.solve(a.T @ (a * (p * (1 - p))[:, None]) + pen, a.T @ (y - p) - pen @ b)
        b += step
        if np.abs(step).max() < 1e-9:
            break
    return b


def ridge_linear(x, y, penalty=1.0):
    a = np.column_stack([np.ones(len(x)), x])
    return np.linalg.solve(a.T @ a + np.diag([0.0] + [penalty] * x.shape[1]), a.T @ y)


# --- features and outcomes -------------------------------------------------------------------

def arrays(root: Path, name: str) -> dict:
    with np.load(root / f"{name}.npz") as z:
        return {k: z[k] for k in z.files}


def session_vwap(d: dict) -> np.ndarray:
    v = np.cumsum(d["v"], axis=1)
    pv = np.cumsum((d["h"] + d["l"] + d["c"]) / 3 * d["v"], axis=1)
    return pv / np.maximum(v, 1e-9)


def before(x: np.ndarray) -> np.ndarray:
    """Median of the LOOKBACK sessions before each one."""
    return pd.Series(x).rolling(LOOKBACK).median().shift(1).to_numpy()


def window(d: dict, m: int) -> tuple[np.ndarray, np.ndarray]:
    """(efficiency, range as a share of price) from moment m to the close."""
    start = d["o"][:, 0] if m == 0 else d["c"][:, m - 1]
    hi = np.maximum(d["h"][:, m:].max(axis=1), start)
    lo = np.minimum(d["l"][:, m:].min(axis=1), start)
    rng = np.maximum(hi - lo, 1e-9)
    return np.abs(d["c"][:, 389] - start) / rng, rng / start


def features(shares: dict, pre: dict, vix: dict, events: dict) -> dict:
    """One ticker: {moment: DataFrame}, one row per complete session. Columns in
    `x_*` are inputs known at the moment; eff, rng, med are the window's outcome
    and its own normal size."""
    keep = np.flatnonzero(shares["complete"])
    keep = keep[keep > 0]
    d = {k: shares[k][keep] for k in "ohlcv"}
    days = shares["days"][keep]
    prev_close = shares["c"][keep - 1, 389]

    where = {x: i for i, x in enumerate(pre["days"])}
    row = np.array([where.get(x, -1) for x in days])
    pick = lambda a: np.where(row >= 0, a[row], np.nan)      # noqa: E731
    pre_hi, pre_lo = np.nanmax(pre["h"], axis=1), np.nanmin(pre["l"], axis=1)
    first = np.argmax(pre["seen"], axis=1)
    pre_open, pre_close = pre["o"][np.arange(len(first)), first], pre["c"][:, 329]
    gap = np.abs(pick(pre_close) / prev_close - 1)
    pre_rng = pick(pre_hi - pre_lo) / prev_close
    pre_eff = pick(np.abs(pre_close - pre_open) / np.maximum(pre_hi - pre_lo, 1e-9))

    vix_days = sorted(vix)
    closes = np.array([vix[x] for x in vix_days])
    at = np.searchsorted(vix_days, days) - 1                 # the last close before the day
    vix_prev = closes[at]
    vix_mean = np.array([closes[i - LOOKBACK + 1:i + 1].mean() for i in at])

    eff_day, rng_day = window(d, 0)
    lag = lambda a: np.concatenate([[np.nan], a[:-1]])       # noqa: E731
    base = {"x_gap": np.sqrt(gap / before(gap)), "x_pre_range": np.log(pre_rng / before(pre_rng)),
            "x_pre_eff": pre_eff, "x_vix": np.log(vix_prev), "x_vix_rel": np.log(vix_prev / vix_mean),
            "x_fomc": np.isin(days, list(events["fomc"])).astype(float),
            "x_data": np.isin(days, list(events["cpi"] | events["jobs"])).astype(float),
            "x_eff_prev": lag(eff_day), "x_rng_prev": lag(np.log(rng_day / before(rng_day)))}
    vw = session_vwap(d)
    out = {}
    for m in (0, 5, 30, 60):
        eff, rng = window(d, m)
        f = dict(base)
        if m >= 30:
            open_ = d["o"][:, 0]
            move = np.abs(d["c"][:, m - 1] / open_ - 1)
            so_far = (d["h"][:, :m].max(axis=1) - d["l"][:, :m].min(axis=1)) / open_
            vol = d["v"][:, :m].sum(axis=1)
            f.update({"x_move": np.sqrt(move / before(move)), "x_range": np.log(so_far / before(so_far)),
                      "x_eff": move / np.maximum(so_far, 1e-9),
                      "x_side": np.abs(2 * (d["c"][:, :m] > vw[:, :m]).mean(axis=1) - 1),
                      "x_vol": np.log(vol / before(vol))})
        f.update({"day": days, "eff": eff, "rng": rng, "med": before(rng), "eff_prev": lag(eff_day)})
        out[m] = pd.DataFrame(f)
    return out


def load_features(root: Path) -> dict:
    """{moment: frame of both tickers}, rows with any missing input dropped."""
    src = root.parent / "hist"
    vix = pd.read_csv(src / "vix_daily.csv")
    vix = dict(zip(vix["date"], vix["close"]))
    events = {n: set(pd.read_csv(src / "events_raw" / f"{n}.csv")["date"]) for n in ("fomc", "cpi", "jobs")}
    parts = {t: features(arrays(root, f"{t}_adj"), arrays(root, f"{t}_pre"), vix, events) for t in TICKERS}
    out = {}
    for m in (0, 5, 30, 60):
        f = pd.concat([parts[t][m].assign(ticker=t) for t in TICKERS]).replace([np.inf, -np.inf], np.nan)
        f = f.dropna().sort_values(["day", "ticker"]).reset_index(drop=True)
        f["year"] = f["day"].str[:4].astype(int)
        f["trend"] = f["eff"] >= TREND
        f["wide"] = f["rng"] > f["med"]
        out[m] = f
    return out


def walk_forward(f: pd.DataFrame, target: str, kind: str = "logit") -> pd.DataFrame:
    """Adds p (estimate), base (training average) and mid (training median
    estimate) for every row from FIRST_TEST_YEAR on, trained on earlier years."""
    cols = [c for c in f if c.startswith("x_")] + (["log_med"] if kind == "linear" else [])
    f = f.assign(log_med=np.log(f["med"]))
    y = np.log(f["rng"]) if target == "log_rng" else f[target].astype(float)
    done = []
    for year in range(FIRST_TEST_YEAR, f["year"].max() + 1):
        tr, te = (f["year"] < year).to_numpy(), (f["year"] == year).to_numpy()
        mu, sd = f.loc[tr, cols].mean(), f.loc[tr, cols].std().replace(0, 1)
        z = ((f[cols] - mu) / sd).to_numpy(float)
        fit = ridge_logit if kind == "logit" else ridge_linear
        b = fit(z[tr], y[tr].to_numpy(float))
        score = b[0] + z @ b[1:]
        p = 1 / (1 + np.exp(-score)) if kind == "logit" else score
        done.append(f[te].assign(p=p[te], base=y[tr].mean(), mid=np.median(p[tr])))
    return pd.concat(done).reset_index(drop=True)


# --- 1. the estimate -----------------------------------------------------------------------------

def auc_se(s: pd.DataFrame, target: str, n: int = 2000, seed: int = 20261231) -> float:
    rng = np.random.default_rng(seed)
    groups = list(s.groupby("day").indices.values())
    y, p = s[target].to_numpy(bool), s["p"].to_numpy()
    vals = []
    for _ in range(n):
        idx = np.concatenate([groups[i] for i in rng.integers(0, len(groups), len(groups))])
        vals.append(auc(y[idx], p[idx]))
    return float(np.std(vals, ddof=1))


def run_estimate(root: Path, db: str | None) -> list[str]:
    feats = load_features(root)
    lines = ["| Moment | Outcome | Days | Base rate | AUC | t | " + " | ".join(f"{a}-{b % 100}" for a, b in PERIODS)
             + " | Brier vs base | Bottom third | Top third | Verdict |", "|" + "---|" * 12]
    extra = []
    for target, name in (("trend", "trend"), ("wide", "size")):
        for m, label in ((0, "09:30"), (30, "10:00"), (60, "10:30")):
            s = walk_forward(feats[m], target)
            s = s[s["day"] <= END].reset_index(drop=True)
            a = auc(s[target], s["p"])
            t = (a - 0.5) / auc_se(s, target)
            parts = [auc(g[target], g["p"]) for g in (s[s["year"].between(*q)] for q in PERIODS)]
            y = s[target].astype(float)
            skill = 1 - ((y - s["p"]) ** 2).mean() / ((y - s["base"]) ** 2).mean()
            third = pd.qcut(s["p"], 3, labels=False)
            low, high = y[third == 0].mean(), y[third == 2].mean()
            ok = t >= BAR_SIX and min(parts) > 0.5 and skill > 0
            lines.append(f"| {label} | {name} | {s['day'].nunique()} | {y.mean():.1%} | {a:.3f} | {t:+.2f} | "
                         + " | ".join(f"{x:.3f}" for x in parts)
                         + f" | {skill:+.2%} | {low:.1%} | {high:.1%} | {'USEFUL' if ok else 'NO'} |")
            if target == "trend":
                same = y[s["eff_prev"] >= TREND].mean(), y[s["eff_prev"] < TREND].mean()
                extra.append(f"- {label}: after a trend day {same[0]:.1%} trend, after a choppy day {same[1]:.1%}. "
                             f"Right with a yes/no call at 50%: {((s['p'] >= .5) == s[target]).mean():.1%}; "
                             f"always saying chop: {1 - y.mean():.1%}.")
    lines += ["", "Same as yesterday:"] + extra
    if db:
        con = sqlite3.connect(f"file:{db}?mode=ro", uri=True)
        q = pd.read_sql("select ticker,timestamp,gamma_regime from signal_snapshots where gamma_regime is not null", con)
        ts = pd.to_datetime(q["timestamp"], utc=True, format="ISO8601").dt.tz_convert("America/New_York")
        q["day"], q["min"] = ts.dt.strftime("%Y-%m-%d"), ts.dt.hour * 60 + ts.dt.minute - 570
        q = q[q["min"].between(25, 29)].sort_values("min").groupby(["ticker", "day"]).last().reset_index()
        j = feats[30].merge(q, on=["ticker", "day"])
        lines += ["", "Dealer gamma just before 10:00, against the rest of the day:"]
        for regime, g in j.groupby("gamma_regime"):
            lines.append(f"- {regime}: {len(g)} ticker-days, {g['day'].nunique()} days, trend {g['trend'].mean():.1%}, "
                         f"range {(g['rng'] / g['med']).mean():.2f}x normal")
    return lines


# --- 2. the setups -------------------------------------------------------------------------------

def bar_ends(d: dict, k: int) -> dict:
    n = len(d["c"])
    return {"h": d["h"].reshape(n, -1, k).max(axis=2), "l": d["l"].reshape(n, -1, k).min(axis=2),
            "c": d["c"][:, k - 1::k]}


def ema8(closes: np.ndarray) -> np.ndarray:
    return pd.Series(closes.ravel()).ewm(span=8, adjust=False).mean().to_numpy().reshape(closes.shape)


def find_trades(d: dict, setup: str, k: int, exit_rule: str) -> list[tuple]:
    """[(day row, side, entry moment, exit moment)] for every complete session."""
    b, vw = bar_ends(d, k), session_vwap(d)
    vw_bar = vw[:, k - 1::k]
    line = vw_bar if setup == "VWAP" else ema8(b["c"])
    out = []
    for i in np.flatnonzero(d["complete"]):
        h, l, c, ln, vb, close = b["h"][i], b["l"][i], b["c"][i], line[i], vw_bar[i], d["c"][i]
        free, count = 0, 0
        for j in range(1, len(c)):
            m = (j + 1) * k
            if m > LAST_ENTRY or count >= MAX_TRADES:
                break
            if m < FIRST_ENTRY or m < free:
                continue
            side = 0
            for s in (1, -1):
                near, far = (l, h) if s > 0 else (h, l)
                if not (s * (near[j] - ln[j]) <= 0 < s * (c[j] - ln[j])):
                    continue
                if setup == "VWAP":
                    ok = (s * (c[:j] - vb[:j]) > 0).mean() >= MOSTLY and s * (near[j - 1] - ln[j - 1]) > 0
                else:
                    ok = (j >= 3 and (s * (near[j - 3:j] - ln[j - 3:j]) > 0).all()
                          and s * (c[j] - vb[j]) > 0 and s * (c[j] - d["o"][i, 0]) > 0)
                if ok:
                    side = s
            if not side:
                continue
            leave = FLAT
            if exit_rule == "2R":
                price = c[j]
                risk = max(side * (price - (l[j] if side > 0 else h[j])), MIN_RISK * price)
                gain = side * (close[m:FLAT] - price)
                hit = np.flatnonzero((gain < -risk) | (gain >= 2 * risk))
                if len(hit):
                    leave = m + int(hit[0]) + 1
            else:
                for n in range(j + 1, FLAT // k):
                    if side * (c[n] - ln[n]) < 0:
                        leave = (n + 1) * k
                        break
            out.append((int(i), side, m, leave))
            free, count = leave, count + 1
    return out


def fill(bars, m: int, since: int | None = None):
    """The first print within GRACE minutes; for an exit, else the latest since `since`."""
    seen = np.flatnonzero(~np.isnan(bars[m:m + GRACE + 1]))
    if len(seen):
        return float(bars[m + seen[0]])
    if since is not None:
        seen = np.flatnonzero(~np.isnan(bars[since:m]))
        if len(seen):
            return float(bars[since + seen[-1]])
    return None


def option_return(bars, m: int, leave: int, h: float) -> float | None:
    if bars is None:
        return None
    a = fill(bars, m)
    z = fill(bars, leave, since=m)
    if a is None or z is None:
        return None
    paid = a + h
    return (((max(z - h, 0.0) - paid) * 100) - FEES) / (paid * 100) * 100


def price_trades(ticker: str, d: dict, book: dict, trades: list[tuple]) -> tuple[pd.DataFrame, int]:
    rows, skipped = [], 0
    for i, side, m, leave in trades:
        day = str(d["days"][i])
        if day not in book or not OPTIONS_FROM <= day <= END:
            continue
        strike = float(math.floor(d["c"][i, m - 1] + 0.5))
        legs = [book[day].get((x, strike)) for x in (("call", "put") if side > 0 else ("put", "call"))]
        h = HALF_SPREAD[ticker]
        r, other = (option_return(x, m, leave, h) for x in legs)
        r3, r0 = option_return(legs[0], m, leave, 3 * h), option_return(legs[0], m, leave, 0)
        if r is None or other is None:
            skipped += 1
            continue
        rows.append({"ticker": ticker, "day": day, "m": m, "held": leave - m, "side": side, "net": r,
                     "excess": (r - other) / 2, "net3": r3, "net0": r0})
    return pd.DataFrame(rows), skipped


def share_moves(ticker: str, d: dict, trades: list[tuple]) -> pd.DataFrame:
    return pd.DataFrame([{"ticker": ticker, "day": str(d["days"][i]), "m": m,
                          "bp": side * (d["c"][i, min(leave, 389)] / d["c"][i, m] - 1) * 1e4}
                         for i, side, m, leave in trades])


def daily(x: pd.DataFrame, col: str) -> pd.Series:
    return x.groupby("day")[col].mean()


def with_estimate(x: pd.DataFrame, est: dict) -> pd.DataFrame:
    """Adds `likely` (the latest estimate says trend) and `was` (it really did from 10:00 on)."""
    a, b = (est[m].set_index(["ticker", "day"]) for m in (30, 60))
    key = pd.MultiIndex.from_frame(x[["ticker", "day"]])
    early, late = ((e["p"] - e["mid"]).reindex(key).to_numpy() for e in (a, b))
    p = np.where(x["m"] >= 60, late, early)
    was = a["eff"].reindex(key).to_numpy()
    return x.assign(likely=np.where(np.isnan(p), np.nan, p > 0), was=np.where(np.isnan(was), np.nan, was >= TREND))


def verdict(net: float, t: float, years: list[float]) -> str:
    if net > 0 and t >= BAR_PASS and min(years) > 0:
        return "PASS"
    return "PROMISING" if net > 0 and t >= BAR_PROMISING else "NO"


def run_setups(root: Path) -> list[str]:
    feats = load_features(root)
    est = {m: walk_forward(feats[m], "trend") for m in (30, 60)}
    raw = {t: arrays(root, f"{t}_raw") for t in TICKERS}
    adj = {t: arrays(root, f"{t}_adj") for t in TICKERS}
    books = {}
    for t in TICKERS:
        with open(root / f"{t}_opt.pkl", "rb") as fh:
            books[t] = pickle.load(fh)
    head = ("| Setup | Exit | Days used | Trades | Traded days | Net a trade | t | Excess over coin | t | "
            + " | ".join(map(str, OPTION_YEARS)) + " | Net, 3x spread | Net, no spread | Wins | Verdict |")
    main, helps = [head, "|" + "---|" * 16], ["| Setup | Exit | Kept | Skipped | Difference | t | Helps? |", "|" + "---|" * 7]
    moves = ["| Setup | Exit | 2016-26 bp a trade | t | 2024-26 | Matching estimate 2018-26 | t | Other days | "
             "Matching day type, known afterwards | Other |", "|" + "---|" * 10]
    known = ["| Setup | Exit | Net on days that really matched | On the others |", "|---|---|---|---|"]
    skipped_total, books_kept = 0, {e: [] for e in EXITS}
    for setup, k in SETUPS:
        want = setup != "VWAP"
        for ex in EXITS:
            got = [price_trades(t, raw[t], books[t], find_trades(raw[t], setup, k, ex)) for t in TICKERS]
            skipped_total += sum(n for _, n in got)
            x = with_estimate(pd.concat([g for g, _ in got]), est)
            kept, rest = x[x["likely"] == want], x[x["likely"] == (not want)]
            books_kept[ex].append(kept.assign(setup=setup))
            for name, s in (("all", x), ("filtered", kept)):
                n, e = daily(s, "net"), daily(s, "excess")
                years = [e[e.index.str[:4] == str(y)].mean() for y in OPTION_YEARS]
                main.append(f"| {setup} | {ex} | {name} | {len(s)} | {len(n)} | {n.mean():+.2f}% | {tstat(n):+.2f} | "
                            f"{e.mean():+.2f}% | {tstat(e):+.2f} | " + " | ".join(f"{y:+.2f}" for y in years)
                            + f" | {daily(s, 'net3').mean():+.2f}% | {daily(s, 'net0').mean():+.2f}% | "
                            f"{(s['net'] > 0).mean():.0%} | **{verdict(n.mean(), tstat(e), years)}** |")
            a, b = daily(kept, "net"), daily(rest, "net")
            w = welch(a, b)
            helps.append(f"| {setup} | {ex} | {a.mean():+.2f}% | {b.mean():+.2f}% | {a.mean() - b.mean():+.2f} | "
                         f"{w:+.2f} | {'YES' if w >= BAR_SIX else 'no'} |")
            y, z = daily(x[x["was"] == want], "net"), daily(x[x["was"] == (not want)], "net")
            known.append(f"| {setup} | {ex} | {y.mean():+.2f}% | {z.mean():+.2f}% |")
            q = with_estimate(pd.concat([share_moves(t, adj[t], find_trades(adj[t], setup, k, ex)) for t in TICKERS]), est)
            q = q[q["day"] <= END]
            al, mt, ot = daily(q, "bp"), daily(q[q["likely"] == want], "bp"), daily(q[q["likely"] == (not want)], "bp")
            ky, kn = daily(q[q["was"] == want], "bp"), daily(q[q["was"] == (not want)], "bp")
            moves.append(f"| {setup} | {ex} | {al.mean():+.2f} | {tstat(al):+.2f} | {al[al.index >= '2024'].mean():+.2f} | "
                         f"{mt.mean():+.2f} | {tstat(mt):+.2f} | {ot.mean():+.2f} | {ky.mean():+.2f} | {kn.mean():+.2f} |")
    lines = ["### Money tests (% of premium, real option prices)", ""] + main
    lines += ["", f"Entries skipped for lack of an option print: {skipped_total}.", "", "### Does the estimate help?", ""] + helps
    lines += ["", "### If the day type were known in advance (not tradable)", ""] + known
    lines += ["", "### The same trades in share price, before costs", ""] + moves
    lines += ["", "### The whole playbook (EMA5 on trend-likely, VWAP on chop-likely)", ""]
    for ex in EXITS:
        p = pd.concat([b for b in books_kept[ex] if b["setup"].iloc[0] != "EMA10"])
        n, e = daily(p, "net"), daily(p, "excess")
        lines.append(f"- {ex}: {len(p)} trades on {len(n)} days, net {n.mean():+.2f}% a trade (t {tstat(n):+.2f}), "
                     f"excess {e.mean():+.2f}% (t {tstat(e):+.2f})")
    return lines


# --- 3. the size of the move -----------------------------------------------------------------------

def straddles(root: Path, m: int) -> pd.DataFrame:
    """Straddle price over share price at moment m, and its net return to 15:30."""
    rows = []
    for t in TICKERS:
        d = arrays(root, f"{t}_raw")
        with open(root / f"{t}_opt.pkl", "rb") as fh:
            book = pickle.load(fh)
        for i in np.flatnonzero(d["complete"]):
            day = str(d["days"][i])
            if day not in book or not OPTIONS_FROM <= day <= END:
                continue
            spot = d["c"][i, m - 1]
            strike = float(math.floor(spot + 0.5))
            legs = [book[day].get((s, strike)) for s in ("call", "put")]
            if any(x is None for x in legs):
                continue
            entry = [fill(x, m) for x in legs]
            leave = [fill(x, FLAT, since=m) for x in legs]
            if None in entry or None in leave:
                continue
            h = HALF_SPREAD[t]
            paid = sum(entry) + 2 * h
            back = sum(max(x - h, 0) for x in leave)
            rows.append({"ticker": t, "day": day, "implied": sum(entry) / spot,
                         "straddle": ((back - paid) * 100 - 2 * FEES) / (paid * 100) * 100})
    return pd.DataFrame(rows)


def monthly_fit(s: pd.DataFrame, cols: list[str], first_day: str) -> np.ndarray:
    """Least squares of log range on cols, refitted each month on earlier days."""
    y, x = np.log(s["rng"]).to_numpy(), np.column_stack([np.ones(len(s))] + [s[c] for c in cols])
    month, out = s["day"].str[:7], np.full(len(s), np.nan)
    for mo in sorted(month[s["day"] >= first_day].unique()):
        te = ((month == mo) & (s["day"] >= first_day)).to_numpy()
        tr = (s["day"] < min(s["day"][te])).to_numpy()
        b, *_ = np.linalg.lstsq(x[tr], y[tr], rcond=None)
        out[te] = x[te] @ b
    return out


def run_size(root: Path) -> list[str]:
    feats = load_features(root)
    lines = ["| Moment | Days | Error: options | Ours | Both | Ours vs options t | Verdict | Both vs options t | Verdict |",
             "|" + "---|" * 9]
    trades = ["| Moment | All days | Forecast most above options (third) | t | Range that day vs options' forecast |", "|" + "---|" * 5]
    for m, label in ((5, "09:35"), (30, "10:00"), (60, "10:30")):
        own = walk_forward(feats[m], "log_rng", "linear")
        s = own.merge(straddles(root, m), on=["ticker", "day"]).sort_values(["day", "ticker"]).reset_index(drop=True)
        s["log_imp"] = np.log(s["implied"])
        start = sorted(s["day"].unique())[250]
        s["opt"], s["both"] = monthly_fit(s, ["log_imp"], start), monthly_fit(s, ["log_imp", "p"], start)
        s = s[s["day"] >= start]
        y = np.log(s["rng"])
        err = {c: (y - s[c]) ** 2 for c in ("opt", "p", "both")}
        cells = []
        for c in ("p", "both"):
            diff = (err["opt"] - err[c]).groupby(s["day"]).mean()
            t = tstat(diff)
            years = [diff[diff.index.str[:4] == str(q)].mean() for q in (2025, 2026)]
            cells.append(f"{t:+.2f} ({years[0]:+.4f}, {years[1]:+.4f}) | "
                         f"{'BETTER' if t >= BAR_SIX and min(years) > 0 else 'WORSE' if t <= -BAR_SIX else 'no difference shown'}")
        lines.append(f"| {label} | {s['day'].nunique()} | " + " | ".join(
            f"{math.sqrt(e.mean()):.3f} (r {np.corrcoef(y, s[c])[0, 1]:.2f})" for c, e in err.items()) + " | " + " | ".join(cells) + " |")
        gap = s["both"] - s["opt"]
        top = s[gap >= gap.quantile(2 / 3)]
        a, b = daily(s, "straddle"), daily(top, "straddle")
        trades.append(f"| {label} | {a.mean():+.2f}% | {b.mean():+.2f}% | {tstat(b):+.2f} | "
                      f"{np.exp((np.log(top['rng']) - top['opt']).mean()):.2f}x |")
    return (["Error = root mean squared error of the log range; r = correlation with the real range.", ""] + lines
            + ["", "Buying the straddle, sold 15:30, after costs:", ""] + trades)


# --- 4. sizing ---------------------------------------------------------------------------------------

def drawdown(x: np.ndarray) -> float:
    c = np.concatenate([[0.0], np.cumsum(x)])
    return float((np.maximum.accumulate(c) - c).max())


def daily_pair(x: pd.DataFrame, ret: str, w: str) -> np.ndarray:
    """[day] sum of weight x return, scaled to an average weight of 1."""
    return ((x[ret] * x[w]).groupby(x["day"]).sum() / x[w].mean()).to_numpy()


def block_wins(base: np.ndarray, new: np.ndarray, n: int = 2000, block: int = 5, seed: int = 20261231) -> float:
    rng, blocks = np.random.default_rng(seed), len(base) // block
    wins = 0
    for _ in range(n):
        idx = (rng.integers(0, len(base) - block + 1, blocks)[:, None] + np.arange(block)).ravel()
        wins += drawdown(new[idx]) < drawdown(base[idx])
    return wins / n


def run_sizing(root: Path, db: str) -> list[str]:
    from analytics.option_replay import E0, single_trade
    feats = load_features(root)
    ratio = {}
    for m in (30, 60):
        own = walk_forward(feats[m], "log_rng", "linear")
        ratio[m] = (np.exp(own["p"]) / own["med"]).set_axis(pd.MultiIndex.from_frame(own[["ticker", "day"]]))
    rows = []
    for t in TICKERS:
        d = arrays(root, f"{t}_raw")
        with open(root / f"{t}_opt.pkl", "rb") as fh:
            book = pickle.load(fh)
        for i in np.flatnonzero(d["complete"]):
            day = str(d["days"][i])
            r = ratio[60].get((t, day))
            trail = d["c"][i, 59] - d["c"][i, 29]
            if day not in book or not OPTIONS_FROM <= day <= END or r is None or trail == 0:
                continue
            side = "call" if trail > 0 else "put"
            bars = book[day].get((side, float(math.floor(d["c"][i, 59] + 0.5))))
            if bars is None:
                continue
            bars = {int(q): float(bars[q]) for q in np.flatnonzero(~np.isnan(bars))}
            h = HALF_SPREAD[t]
            a = single_trade(bars, side, 60, E0, h, h, FEES)
            b = single_trade(bars, side, 60, {**E0, "stop_loss_pct": WILD_STOP}, h, h, FEES)
            if a is None or b is None:
                continue
            wild = r >= WILD
            rows.append({"ticker": t, "day": day, "wild": wild, "one": 1.0, "w": WILD_SIZE if wild else 1.0,
                         "ret": a.ret_pct, "wide": b.ret_pct if wild else a.ret_pct})
    x = pd.DataFrame(rows).sort_values(["day", "ticker"])
    lines = [f"Morning 10:30 rule: {len(x)} trades on {x['day'].nunique()} days, {x['wild'].sum()} of them on wild days. "
             f"Mean return, wild days {x.loc[x['wild'], 'ret'].mean():+.2f}% (sd {x.loc[x['wild'], 'ret'].std():.1f}), "
             f"others {x.loc[~x['wild'], 'ret'].mean():+.2f}% (sd {x.loc[~x['wild'], 'ret'].std():.1f}).", "",
             "| Version (same average size) | Mean a trade | Deepest drawdown (in full-size premiums) | Smaller drawdown in resamples | Verdict |",
             "|---|---|---|---|---|"]
    base = daily_pair(x, "ret", "one")
    mean = lambda r, w: (x[r] * x[w]).sum() / x[w].sum()          # noqa: E731
    lines.append(f"| Today | {mean('ret', 'one'):+.2f}% | {drawdown(base) / 100:.1f} | - | - |")
    for name, r, w in (("Smaller and wider stop (main test)", "wide", "w"), ("Smaller only", "ret", "w"), ("Wider stop only", "wide", "one")):
        new = daily_pair(x, r, w)
        share = block_wins(base, new)
        v = ("HELPS" if share >= 0.95 and mean(r, w) >= mean("ret", "one") else "NO") if "main" in name else "-"
        lines.append(f"| {name} | {mean(r, w):+.2f}% | {drawdown(new) / 100:.1f} | {share:.0%} | {v} |")

    con = sqlite3.connect(f"file:{db}?mode=ro", uri=True)
    cols = "ticker, contracts, entry_price, entry_time, pnl"
    own = [("Autopilot", pd.read_sql(f"select {cols} from positions where pnl is not null and status != 'open' "
                                     "and opened_by like '%auto%'", con))]
    for name, key in (("Morning 10:30", "agent_morning"), ("Morning, skips quiet premarkets", "agent_calm")):
        own.append((name, pd.read_sql(f"select {cols} from shadow_positions where pnl is not null and status != 'open' "
                                      f"and strategy = '{key}'", con)))
    lines += ["", "The bots' own closed trades, smaller on wild days, same average size:", "",
              "| Bot | Trades | First | On wild days | Today: mean, drawdown | Sized: mean, drawdown | Enough? |", "|" + "---|" * 7]
    for name, q in own:
        ts = pd.to_datetime(q["entry_time"], utc=True, format="ISO8601").dt.tz_convert(ZoneInfo("America/New_York"))
        q["day"], q["m"] = ts.dt.strftime("%Y-%m-%d"), ts.dt.hour * 60 + ts.dt.minute - 570
        q["ret"] = q["pnl"] / (q["entry_price"] * q["contracts"] * 100) * 100
        q["r"] = [ratio[60 if m >= 60 else 30].get((t, day), np.nan) for t, day, m in zip(q["ticker"], q["day"], q["m"])]
        total, q = len(q), q.dropna(subset=["r"]).sort_values("entry_time")
        q["one"], q["w"] = 1.0, np.where(q["r"] >= WILD, WILD_SIZE, 1.0)
        n = int((q["r"] >= WILD).sum())
        cell = lambda w: f"{(q['ret'] * q[w]).sum() / q[w].sum():+.2f}%, {drawdown(daily_pair(q, 'ret', w)) / 100:.1f}"   # noqa: E731
        lines.append(f"| {name} | {len(q)} of {total} | {q['day'].min()} | {n} | {cell('one')} | {cell('w')} | "
                     f"{'yes' if n >= 30 else 'too few'} |")
    return lines


def main() -> None:
    p = argparse.ArgumentParser()
    p.add_argument("root", type=Path)
    p.add_argument("part", choices=("estimate", "setups", "size", "sizing"))
    p.add_argument("--db")
    a = p.parse_args()
    run = {"estimate": lambda: run_estimate(a.root, a.db), "setups": lambda: run_setups(a.root),
           "size": lambda: run_size(a.root), "sizing": lambda: run_sizing(a.root, a.db)}[a.part]
    text = "\n".join(run())
    (a.root / f"{a.part}.md").write_text(text + "\n", encoding="utf-8")
    print(text)


if __name__ == "__main__":
    main()
