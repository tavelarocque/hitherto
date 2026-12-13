#!/usr/bin/env python3
"""examples/market_beta.hto and examples/market_beta_lagged.hto on the
real day of 200 stocks, each checked three ways.

1. By hand. Each stock's one-minute prices, carried forward, are made
   with pandas' resample on one regular grid, and the beta and the
   correlation to the index with pandas' own rolling `cov`, `var` and
   `corr`, which pair the two series where both have a value. That is
   a second computation that shares nothing with hto_rt.paired but
   pandas. At every row both have, the two must agree to 1e-9 relative
   (pandas' rolling sums carry rounding from earlier rows), and be
   missing at the same rows.

2. The promise. At each of several cut times a second day is made that
   keeps every row up to the cut and differs after it: prices moved,
   rows dropped, a quarter of the stocks stopping at the cut, and the
   index changed. Every feature row at or before the cut must be
   identical in the two runs, to the bit. The label is read as a
   feature too, and must show its leak.

3. How long it takes on the whole day, three runs. One machine, one
   day: a figure to know, not a benchmark.

Last, it prints the median of each feature at the end of the day over the
40 most traded stocks, the figures docs/42 and docs/44 quote.

Needs the panel exported by scripts/export_panel.py (demo/data/panels,
which git ignores), pandas, numpy and pyarrow. Exit code 0 when all
agree, 1 when something differs, 2 when the panel is not there.
"""

import os
import sys
import time

HERE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.dirname(HERE)
sys.path.insert(0, HERE)
sys.path.insert(0, ROOT)

import numpy as np  # noqa: E402
import pandas as pd  # noqa: E402

import hitherto  # noqa: E402

DATE = "2020-01-30"
DATA = os.path.join(ROOT, "demo", "data", "panels", DATE)
PROGRAMS = ("market_beta.hto", "market_beta_lagged.hto")
CUTS = 6
MINUTE = pd.Timedelta("1min")
HOUR = pd.Timedelta("60min")


def load():
    def series(df):
        df = df.sort_values("ts", kind="stable")
        return pd.Series(df["value"].to_numpy(dtype="float64"), index=pd.DatetimeIndex(df["ts"]))

    mid = {str(k): series(g) for k, g in pd.read_parquet(os.path.join(DATA, "mid.parquet")).groupby("symbol", sort=True)}
    return mid, series(pd.read_parquet(os.path.join(DATA, "index.parquet")))


def carried(s, until=None):
    """The latest value at or before each whole minute, from the minute
    holding the first row: what asof(bar(s, 1min, count), s) gives. A
    stock's bars run on to the minute holding `until`, the end of the
    whole day, as the bars of a panel do (docs/19); a plain stream's stop
    at its own last row."""
    bars = s.resample(MINUTE, closed="right", label="right", origin="epoch").last()
    if until is not None:
        last = until.ceil(MINUTE)
        bars = bars.reindex(pd.date_range(bars.index[0], last, freq=MINUTE))
    return bars.ffill()


def hand_paired(ret, y):
    """The beta and correlation of `ret` against the stream `y` over the
    last hour, with pandas' own rolling statistics. The rows are those of
    either, with `y` cut at the stock's first row, as beside a panel."""
    rows = ret.index.union(y.index[y.index >= ret.index[0]])
    x, y = ret.reindex(rows), y.reindex(rows)
    both = x.notna() & y.notna()
    pairs = both.astype("float64").rolling(HOUR, closed="right").sum()
    cov = x.rolling(HOUR, closed="right").cov(y)
    var = y.where(both).rolling(HOUR, closed="right").var()
    corr = x.rolling(HOUR, closed="right").corr(y)
    enough = pairs >= 30
    return (cov / var).where(enough & (var > 0)), corr.where(enough).clip(-1, 1)


def by_hand(mid, index):
    """{program: {feature: {symbol: series}}} with pandas' own rolling
    statistics."""
    index_px = carried(index)
    index_ret = index_px / index_px.shift(freq=MINUTE) - 1
    index_before = index_ret.shift(freq=MINUTE)  # shift(index_ret, 1min)
    end = max(max(s.index[-1] for s in mid.values()), index.index[-1])
    beta, corr, lagged, same = {}, {}, {}, {}
    for sym, s in mid.items():
        px = carried(s, until=end)
        # shift(px, 1min) moves the timestamps, so ret has a row one minute
        # after the last price, missing, as in the language.
        ret = px / px.shift(freq=MINUTE) - 1
        beta[sym], corr[sym] = hand_paired(ret, index_ret)
        after, _ = hand_paired(ret, index_before)
        lagged[sym] = beta[sym] + after
    return {
        "market_beta.hto": {"exposure": beta, "fit": corr},
        "market_beta_lagged.hto": {"exposure": lagged, "same": beta},
    }


def compare_by_hand(out, hand):
    rows = worst = 0
    for name, wanted in hand.items():
        for sym, got in out["features"][name].items():
            want = wanted[sym]
            common = got.index.intersection(want.index)
            a, b = got.reindex(common).to_numpy(), want.reindex(common).to_numpy()
            if not np.array_equal(np.isnan(a), np.isnan(b)):
                k = int(np.flatnonzero(np.isnan(a) != np.isnan(b))[0])
                print("BY HAND: `%s` of %s is missing in one and not the other at %s: %r against %r"
                      % (name, sym, common[k], a[k], b[k]))
                return None
            ok = ~np.isnan(a)
            if ok.any():
                rel = np.abs(a[ok] - b[ok]) / np.maximum(1.0, np.abs(b[ok]))
                worst = max(worst, float(rel.max()))
            rows += int(ok.sum())
    if worst > 1e-9:
        print("BY HAND: values differ by %.2e relative" % worst)
        return None
    return rows, worst


def changed_after(rng, mid, index, cut):
    """A day equal to this one up to `cut` and different after it."""
    stops = set(rng.choice(sorted(mid), size=len(mid) // 4, replace=False))
    out = {}
    for sym, s in mid.items():
        before = s[s.index <= cut]
        after = s[s.index > cut]
        if sym in stops or len(after) == 0:
            if len(before):
                out[sym] = before
            continue
        keep = rng.random(len(after)) > 0.3
        after = after[keep] * rng.uniform(0.97, 1.03, int(keep.sum()))
        both = pd.concat([before, after])
        if len(both):
            out[sym] = both
    after = index[index.index > cut]
    index2 = pd.concat([index[index.index <= cut], after * rng.uniform(0.98, 1.02, len(after))])
    # The moment the day ends is held fixed, as the language's promise is
    # stated (README, Limits): if the last row of the whole day was a
    # stock's and was dropped, it is put back.
    end = max(s.index[-1] for s in mid.values())
    if end > index.index[-1] and max(s.index[-1] for s in out.values()) < end:
        sym = next(k for k, s in mid.items() if s.index[-1] == end)
        last = mid[sym].iloc[-1:]
        out[sym] = pd.concat([out[sym], last]) if sym in out else last
    return out, index2


def check_promise(prog, mid, index, first):
    rng = np.random.default_rng(7)
    start, end = index.index[0], index.index[-1]
    rows = 0
    caught = 0
    for k in range(CUTS):
        cut = start + (end - start) * (k + 1) / (CUTS + 1)
        cut = cut.floor("s") - pd.Timedelta(1, "ns") if k % 2 else cut
        mid2, index2 = changed_after(rng, mid, index, cut)
        second = prog.run(mid=mid2, index=index2)
        for name, panel in first["features"].items():
            for sym, s in panel.items():
                a = s[s.index <= cut]
                b = second["features"][name].get(sym)
                b = b[b.index <= cut] if b is not None else a.iloc[0:0]
                if not (a.index.equals(b.index) and np.array_equal(a.to_numpy(), b.to_numpy(), equal_nan=True)):
                    print("PROMISE BROKEN: `%s` of %s changed at or before the cut %s" % (name, sym, cut))
                    return None
                rows += len(a)
        moved = False
        for sym, s in first["labels"]["fwd_ret"].items():
            a = s[s.index <= cut]
            b = second["labels"]["fwd_ret"].get(sym)
            b = b[b.index <= cut] if b is not None else a.iloc[0:0]
            if not (a.index.equals(b.index) and np.array_equal(a.to_numpy(), b.to_numpy(), equal_nan=True)):
                moved = True
                break
        caught += moved
    return rows, caught


def medians_at_the_end(out, mid):
    """The median of each feature's last value over the 40 most traded
    stocks."""
    busiest = sorted(mid, key=lambda k: len(mid[k]))[-40:]
    found = []
    for name, panel in out["features"].items():
        last = [panel[k].dropna().iloc[-1] for k in busiest if k in panel and panel[k].notna().any()]
        found.append("%s %.3f" % (name, float(np.median(last))))
    return ", ".join(found)


def main():
    """Check 2020-01-30, or the days named (YYYY-MM-DD), or `all` exported days."""
    global DATE, DATA
    days = sys.argv[1:] or [DATE]
    if days == ["all"]:
        panels = os.path.dirname(DATA)
        days = sorted(d for d in os.listdir(panels) if os.path.exists(os.path.join(panels, d, "mid.parquet")))
    for day in days:
        DATE, DATA = day, os.path.join(os.path.dirname(DATA), day)
        rc = check_day()
        if rc != 0:
            return rc
    return 0


def check_day():
    if not os.path.exists(os.path.join(DATA, "mid.parquet")):
        print("the panel for %s is not in demo/data/panels: run scripts/export_panel.py first" % DATE)
        return 2
    mid, index = load()
    hands = by_hand(mid, index)
    for name in PROGRAMS:
        prog = hitherto.compile_file(os.path.join(ROOT, "examples", name))
        times = []
        for _ in range(3):
            t = time.perf_counter()
            out = prog.run(mid=mid, index=index)
            times.append(time.perf_counter() - t)
        hand = compare_by_hand(out, hands[name])
        if hand is None:
            return 1
        promise = check_promise(prog, mid, index, out)
        if promise is None:
            return 1
        rows, caught = promise
        if caught != CUTS:
            print("%s: the label showed its leak at only %d of %d cuts" % (name, caught, CUTS))
            return 1
        print("%s on %d stocks of %s: by hand, %d values agree within %.1e relative; with the day changed "
              "after each of %d cuts, %d feature rows at or before the cut stayed identical and the label "
              "showed its leak at all %d; %.2f to %.2f s a run; at the end of the day, median over the 40 "
              "most traded: %s"
              % (name, len(mid), DATE, hand[0], hand[1], CUTS, rows, CUTS, min(times), max(times),
                 medians_at_the_end(out, mid)))
    return 0


if __name__ == "__main__":
    sys.exit(main())
