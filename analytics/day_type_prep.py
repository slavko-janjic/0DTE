"""Compact arrays for analytics/day_type.py, from a COPY of the research cache.

    python -m analytics.day_type_prep <history copy> <output dir>

Bars become [day, minute] arrays; minutes that never printed carry the last close
and zero volume. Half days are dropped by the volume rule of the spec."""
import glob
import pickle
import sys
from concurrent.futures import ProcessPoolExecutor
from pathlib import Path

import numpy as np
import pandas as pd

HALF_DAY_SHARE = 0.10


def load(pattern: str, start: int, n: int) -> dict:
    """{days, o, h, l, c, v (day x n), seen (day x n)}; minute 0 = `start` minutes after midnight ET."""
    df = pd.concat([pd.read_csv(f) for f in sorted(glob.glob(pattern))])
    ts = pd.to_datetime(df["t"], utc=True, format="ISO8601").dt.tz_convert("America/New_York")
    minute = (ts.dt.hour * 60 + ts.dt.minute - start).to_numpy()
    day = ts.dt.strftime("%Y-%m-%d").to_numpy().astype(str)
    ok = (minute >= 0) & (minute < n)
    days, row = np.unique(day[ok], return_inverse=True)
    out = {"days": days}
    for k in "ohlcv":
        a = np.full((len(days), n), np.nan)
        a[row, minute[ok]] = df[k].to_numpy()[ok]
        out[k] = a
    out["seen"] = ~np.isnan(out["c"])
    out["v"] = np.nan_to_num(out["v"])
    c = pd.DataFrame(out["c"]).ffill(axis=1).to_numpy()
    for k in "ohl":
        out[k] = np.where(out["seen"], out[k], c)
    out["c"] = c
    return out


def shares(job):
    pattern, out = job
    d = load(pattern, 570, 390)
    seen, v = d["seen"], d["v"]
    last = 389 - np.argmax(seen[:, ::-1], axis=1)
    late = v[:, 225:389].sum(axis=1) / np.maximum(v.sum(axis=1), 1)
    d["complete"] = seen[:, 0] & seen[:, 29] & (seen.sum(axis=1) >= 300) & (last >= 385) & (late >= HALF_DAY_SHARE)
    np.savez(out, **d)
    dropped = d["days"][(last >= 385) & (late < HALF_DAY_SHARE)]
    return f"{out}: {len(d['days'])} days, {d['complete'].sum()} complete, half days by volume: {list(dropped)}"


def premarket(job):
    pattern, out = job
    d = load(pattern, 240, 330)
    np.savez(out, **d)
    return f"{out}: {len(d['days'])} days"


def options(job):
    pattern, out = job
    res = {}
    for f in sorted(glob.glob(pattern)):
        df = pd.read_csv(f)
        for (day, side, strike), g in df.groupby(["day", "side", "strike"], sort=False):
            a = np.full(390, np.nan, dtype=np.float32)
            a[g["minute"].to_numpy()] = g["vwap"].to_numpy()
            res.setdefault(day, {})[(side, float(strike))] = a
    with open(out, "wb") as fh:
        pickle.dump(res, fh)
    return f"{out}: {len(res)} days"


def main(src: str, dst: str) -> None:
    Path(dst).mkdir(parents=True, exist_ok=True)
    with ProcessPoolExecutor(8) as pool:
        jobs = []
        for t in ("SPY", "QQQ"):
            jobs += [pool.submit(shares, (f"{src}/{t}_*.csv.gz", f"{dst}/{t}_adj.npz")),
                     pool.submit(shares, (f"{src}/raw/{t}_*.csv.gz", f"{dst}/{t}_raw.npz")),
                     pool.submit(premarket, (f"{src}/premarket/{t}_*.csv.gz", f"{dst}/{t}_pre.npz")),
                     pool.submit(options, (f"{src}/ema_short/options/{t}_*.csv.gz", f"{dst}/{t}_opt.pkl"))]
        for j in jobs:
            print(j.result())


if __name__ == "__main__":
    main(sys.argv[1], sys.argv[2])
