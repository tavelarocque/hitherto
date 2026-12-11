#!/usr/bin/env python3
"""Why the betas of the real day are low at high frequency: the measurements
behind docs/44.

Over the last hour of the 200-stock day (and the last three hours where
said), for the 40 most traded stocks:

1. A trailing Hayashi-Yoshida covariance of each stock with the index,
   from every row of each, with no clock. It pairs every move of the
   stock with every move of the index whose time intervals overlap, so it
   corrects for the two being seen at different moments. It is worked out
   here two ways, by brute force and with prefix sums, and the two are
   first compared on random data.
2. The index's variance and the median covariance on clocks of one second
   to five minutes, carried prices on a regular grid.
3. Betas from one-minute returns, from five-minute returns, and Dimson
   betas: the sum of the betas on the index's return in the same minute
   and in the minutes before.

Every figure here is measured outside the language, with numpy and pandas,
on one day. Needs the panel exported by scripts/export_panel.py
(demo/data/panels, which git ignores). Exit code 0 after printing, 1 when
the two Hayashi-Yoshida computations disagree, 2 when the panel is not
there.
"""

import math
import os
import sys

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)

import numpy as np  # noqa: E402
import pandas as pd  # noqa: E402

import check_beta_real_day as real  # noqa: E402

HOUR = pd.Timedelta("60min")


def hy_brute(tx, x, ty, y, t, w):
    """Hayashi-Yoshida covariance and the two realised variances over
    (t - w, t], straight from the definition."""
    ix = [k for k in range(len(tx)) if t - w < tx[k] <= t]
    iy = [k for k in range(len(ty)) if t - w < ty[k] <= t]
    dx = [(tx[ix[m - 1]], tx[ix[m]], x[ix[m]] - x[ix[m - 1]]) for m in range(1, len(ix))]
    dy = [(ty[iy[m - 1]], ty[iy[m]], y[iy[m]] - y[iy[m - 1]]) for m in range(1, len(iy))]
    hy = math.fsum(u * v for a, b, u in dx for c, d, v in dy if a < d and c < b)
    return hy, math.fsum(u * u for _, _, u in dx), math.fsum(v * v for _, _, v in dy)


def hy_fast(tx, x, ty, y, times, w):
    """The same at every t in `times`. For one move of x over (a, b], the
    moves of y that overlap it add up to y at its first row at or after b
    less y at its last row at or before a, each kept inside the window, so
    the double sum becomes prefix sums. Only rows at or before t enter the
    value at t."""
    tx, x, ty, y, times = (np.asarray(v, dtype="float64") for v in (tx, x, ty, y, times))
    y = y - y[0]
    dx = np.diff(x)
    nx = np.searchsorted(ty, tx[1:], side="left")
    pv = np.searchsorted(ty, tx[:-1], side="right") - 1
    yn = np.where(nx < len(ty), y[np.minimum(nx, len(ty) - 1)], 0.0)
    yp = np.where(pv >= 0, y[np.maximum(pv, 0)], 0.0)
    zero = np.zeros(1)
    d = np.concatenate((zero, np.cumsum(dx)))
    a = np.concatenate((zero, np.cumsum(dx * yn)))
    b = np.concatenate((zero, np.cumsum(dx * yp)))
    x2 = np.concatenate((zero, np.cumsum(dx * dx)))
    y2 = np.concatenate((zero, np.cumsum(np.diff(y) ** 2)))
    last = len(tx) - 1
    p = np.searchsorted(tx, times - w, side="right")
    q = np.searchsorted(tx, times, side="right") - 1
    r = np.searchsorted(ty, times - w, side="right")
    s = np.searchsorted(ty, times, side="right") - 1
    lo = np.minimum(p, last)
    hi = np.maximum(np.minimum(q, last), lo)
    some_y = s >= r
    sc, rc = np.clip(s, 0, len(ty) - 1), np.minimum(r, len(ty) - 1)
    ts = np.where(some_y, ty[sc], 0)
    tr = np.where(some_y, ty[rc], 0)
    ks = np.clip(np.searchsorted(tx[1:], ts, side="right"), lo, hi)
    kr = np.clip(np.searchsorted(tx[:-1], tr, side="left"), lo, hi)
    upper = (a[ks] - a[lo]) + y[sc] * (d[hi] - d[ks])
    lower = (b[hi] - b[kr]) + y[rc] * (d[kr] - d[lo])
    return upper - lower, x2[hi] - x2[lo], np.where(some_y, y2[sc] - y2[rc], 0.0)


def check_the_two_ways():
    rng = np.random.default_rng(1)
    worst = 0.0
    for trial in range(300):
        tx = np.sort(rng.choice(200, size=rng.integers(1, 40), replace=False)).astype(float)
        ty = np.sort(rng.choice(200, size=rng.integers(1, 40), replace=False)).astype(float)
        if trial % 3 == 0:  # many shared timestamps
            ty = np.sort(rng.choice(tx, size=min(len(ty), len(tx)), replace=False))
        x = 100 + np.cumsum(rng.normal(size=len(tx)))
        y = 50 + np.cumsum(rng.normal(size=len(ty)))
        times = np.union1d(tx, ty)
        w = float(rng.integers(1, 120))
        fast = hy_fast(tx, x, ty, y, times, w)
        for m, t in enumerate(times):
            for got, want in zip((v[m] for v in fast), hy_brute(tx, x, ty, y, t, w)):
                worst = max(worst, abs(got - want) / max(1.0, abs(want)))
    return worst


def on_clock(s, end, span, step):
    grid = pd.date_range(end=end, periods=int(span / pd.Timedelta(step)) + 1, freq=step)
    return s.reindex(s.index.union(grid)).ffill().reindex(grid)


def beta(r, m):
    ok = r.notna() & m.notna()
    r, m = r[ok].to_numpy(), m[ok].to_numpy()
    return np.cov(r, m)[0, 1] / np.var(m, ddof=1)


def main():
    if not os.path.exists(os.path.join(real.DATA, "mid.parquet")):
        print("the panel for %s is not in demo/data/panels: run scripts/export_panel.py first" % real.DATE)
        return 2
    worst = check_the_two_ways()
    print("Hayashi-Yoshida by brute force and by prefix sums, 300 random cases: within %.1e relative" % worst)
    if worst > 1e-9:
        return 1
    mid, index = real.load()
    busiest = sorted(mid, key=lambda k: len(mid[k]))[-40:]
    end = pd.Timestamp(max(s.index[-1].value for s in mid.values()), tz="UTC")
    w = float(HOUR.value)
    ti, yi = index.index.asi8.astype("float64"), index.to_numpy()
    at = np.array([float(end.value)])

    print("index variance over the last hour, in price units:")
    for step in ("1s", "10s", "1min", "5min"):
        print("  on a %4s clock  %.3f" % (step, float((on_clock(index, end, HOUR, step).diff() ** 2).sum())))
    print("  from every row   %.3f" % hy_fast(ti, yi, ti, yi, at, w)[2][0])

    hy, beta_hy, cov = [], [], {step: [] for step in ("1s", "1min", "5min")}
    for k in busiest:
        s = mid[k].dropna()
        c, _, vy = hy_fast(s.index.asi8.astype("float64"), s.to_numpy(), ti, yi, at, w)
        hy.append(c[0])
        beta_hy.append(c[0] / vy[0])
        for step in cov:
            cov[step].append(float((on_clock(s, end, HOUR, step).diff() * on_clock(index, end, HOUR, step).diff()).sum()))
    print("median covariance with the index over the last hour, 40 most traded, in price units:")
    print("  Hayashi-Yoshida %.3f, 1 s clock %.3f, 1 min %.3f, 5 min %.3f"
          % (np.median(hy), np.median(cov["1s"]), np.median(cov["1min"]), np.median(cov["5min"])))
    print("median Hayashi-Yoshida beta from every row: %.3f" % np.median(beta_hy))
    rows = [int(((mid[k].index > end - HOUR) & (mid[k].index <= end)).sum()) for k in busiest]
    print("median rows of a stock in the last hour: %d" % np.median(rows))

    for hours in (1, 3):
        span = HOUR * hours
        spare = pd.Timedelta("10min")
        m1 = on_clock(index, end, span + spare, "1min").pct_change(fill_method=None)
        m5 = on_clock(index, end, span, "5min").pct_change(fill_method=None)
        one, five, dimson = [], [], {1: [], 3: [], 5: []}
        for k in busiest:
            r1 = on_clock(mid[k], end, span + spare, "1min").pct_change(fill_method=None)
            lagged = [beta(r1.iloc[10:], m1.shift(j).iloc[10:]) for j in range(6)]
            one.append(lagged[0])
            for last in dimson:
                dimson[last].append(sum(lagged[: last + 1]))
            five.append(beta(on_clock(mid[k], end, span, "5min").pct_change(fill_method=None), m5))
        print("last %d h, median beta: 1-min returns %.3f; Dimson with lags 0 to 1 %.3f, 0 to 3 %.3f, "
              "0 to 5 %.3f; 5-min returns %.3f"
              % (hours, np.median(one), np.median(dimson[1]), np.median(dimson[3]), np.median(dimson[5]),
                 np.median(five)))
    return 0


if __name__ == "__main__":
    sys.exit(main())
