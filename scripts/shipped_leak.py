#!/usr/bin/env python3
"""A leak that shipped, measured where the truth is known.

Four strategies in the folder `lookahead_bias` of
github.com/freqtrade/freqtrade-strategies put an indicator on a scale
from 0 to 1 using the smallest and largest value of the whole table of
prices, and trade on where it sits. One of them buys when a baseline of
the price is below a small number on that scale.

examples/leak_minmax.hto is that feature, and it does not compile. This
script runs the rule both ways, with the scale taken over the whole
sample and over the rows so far, on 200 invented days where nothing
predicts the next step of the price. A rule that only uses the past
must then average a return of zero after its entries. What the leaking
rule averages instead is what the leak is worth there.

Everything is worked out a second time in numpy, with no Hitherto, no
pandas windows and none of the runtime module, and the two must agree at
every bar. The honest scale is also checked against a changed future.

What was decided before the first run is in
docs/26-minmax-and-a-shipped-leak.md.

Needs pandas and numpy. Usage, from the repo root:
    python3 scripts/shipped_leak.py
"""

import os
import sys

HERE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.dirname(HERE)
sys.path.insert(0, HERE)
sys.path.insert(0, os.path.join(ROOT, "runtime"))

try:
    import numpy as np
    import pandas as pd
except ImportError as missing:
    print("this script needs numpy and pandas: %s" % missing)
    sys.exit(2)

import itch_inputs  # noqa: E402

PROGRAM = """input mid : Stream[event, lag 0ms]

let high  = bar(mid, 1min, max)
let low   = bar(mid, 1min, min)
let close = bar(mid, 1min, last)
let base  = (rolling(high, 26min, trailing, max, 26) + rolling(low, 26min, trailing, min, 26)) / 2

feature honest = minmax(base, expanding)
label leaking  = minmax(base, full_sample)
label ahead    = lead(close, 30min) / close - 1
"""
LEAK = "feature level = minmax(base, full_sample)\n"  # in place of the label, this must be refused

SECOND = 1_000_000_000  # times are whole nanoseconds since the start, as in the data
BAR = 60 * SECOND
WINDOW = 26  # bars behind the baseline
AHEAD = 30  # bars to the outcome
THRESHOLDS = (0.05, 0.0128)  # a round number, and the one published with the strategy
DAYS = 200
STEPS = 23_400  # seconds in a trading day
STEP = 0.01
START = pd.Timestamp("2026-01-05 14:30:00", tz="UTC")
CUTS = [1100 * j for j in range(1, 21)]  # seconds into the first day


def walk(seed, steps=STEPS, start=100.0):
    """A price that starts at 100 and moves by a draw from a normal
    distribution each second. Nothing predicts its next step."""
    return start + np.cumsum(np.random.RandomState(seed).normal(0.0, STEP, steps))


def every_second(count):
    return np.arange(1, count + 1, dtype="int64") * SECOND


def as_stream(stamps, prices):
    return pd.Series(np.asarray(prices, dtype="float64"), index=START + pd.to_timedelta(np.asarray(stamps), unit="ns"))


# --- the second route ---


def by_hand(stamps, prices):
    """Bars, baseline, both scales and the outcome from rows of
    (nanoseconds since the start, price). Returns the stamps of the bars
    and three arrays with a value for each bar."""
    bar_of = -(-np.asarray(stamps, dtype="int64") // BAR)  # the bar a row falls in: a row on the minute belongs to it
    first, last = int(bar_of[0]), int(bar_of[-1])
    count = last - first + 1
    high, low, close = (np.full(count, np.nan) for _ in range(3))
    for b, price in zip(bar_of - first, prices):
        if price == price:
            high[b] = price if high[b] != high[b] else max(high[b], price)
            low[b] = price if low[b] != low[b] else min(low[b], price)
            close[b] = price
    base = np.full(count, np.nan)
    for k in range(WINDOW - 1, count):
        highs, lows = high[k - WINDOW + 1 : k + 1], low[k - WINDOW + 1 : k + 1]
        if not np.isnan(highs).any() and not np.isnan(lows).any():
            base[k] = (highs.max() + lows.min()) / 2
    honest, leaking = np.full(count, np.nan), np.full(count, np.nan)
    known = base[~np.isnan(base)]
    lowest = highest = None
    for k in range(count):
        if base[k] != base[k]:
            continue
        lowest = base[k] if lowest is None else min(lowest, base[k])
        highest = base[k] if highest is None else max(highest, base[k])
        if highest > lowest:
            honest[k] = (base[k] - lowest) / (highest - lowest)
        if known.max() > known.min():
            leaking[k] = (base[k] - known.min()) / (known.max() - known.min())
    ahead = np.full(count, np.nan)
    ahead[: count - AHEAD] = close[AHEAD:] / close[: count - AHEAD] - 1
    return (np.arange(first, last + 1, dtype="int64") * BAR, honest, leaking, ahead)


def compiled_run():
    python, complaint = itch_inputs.compile_source(PROGRAM)
    if python is None:
        raise SystemExit("the compiler refused the program of this script:\n%s" % complaint)
    namespace = {}
    exec(compile(python, "shipped_leak.py", "exec"), namespace)
    return namespace["run"]


def from_program(run, stream, bars):
    """The program's three outputs as arrays over the bars the second
    route found, with a missing value where the program has no row."""
    result = run(stream)
    index = START + pd.to_timedelta(bars, unit="ns")
    return tuple(series.reindex(index).to_numpy(dtype="float64") for series in (
        result["features"]["honest"], result["labels"]["leaking"], result["labels"]["ahead"])), result


def compare(what, run, stamps, prices):
    """Both routes on one series. Returns (problems, bars, honest,
    leaking, ahead) with the arrays of the compiled program."""
    bars, honest, leaking, ahead = by_hand(stamps, prices)
    (got_honest, got_leaking, got_ahead), result = from_program(run, as_stream(stamps, prices), bars)
    problems = []
    for name, got, want in (("honest", got_honest, honest), ("leaking", got_leaking, leaking), ("ahead", got_ahead, ahead)):
        if not np.array_equal(np.isnan(got), np.isnan(want)):
            problems.append("%s: `%s` is missing at different bars in the two routes (%d bars)"
                            % (what, name, int((np.isnan(got) != np.isnan(want)).sum())))
        elif not np.allclose(got, want, rtol=0, atol=1e-12, equal_nan=True):
            problems.append("%s: `%s` differs between the two routes by up to %.3g"
                            % (what, name, np.nanmax(np.abs(got - want))))
    for threshold in THRESHOLDS:
        for name, got, want in (("honest", got_honest, honest), ("leaking", got_leaking, leaking)):
            if not np.array_equal(got < threshold, want < threshold):
                problems.append("%s: the entries of the %s rule at %s differ between the two routes" % (what, name, threshold))
    # The program has no row that the second route does not know of.
    extra = sum(int(len(series.dropna().index.difference(START + pd.to_timedelta(bars, unit="ns"))))
                for series in (result["features"]["honest"], result["labels"]["leaking"]))
    if extra:
        problems.append("%s: the program has %d valued rows at bars the second route does not have" % (what, extra))
    return problems, bars, got_honest, got_leaking, got_ahead


def entries(level, ahead, threshold):
    """The outcomes after the entries of a rule: bars where the level is
    below the threshold and the outcome 30 bars on exists."""
    return ahead[(level < threshold) & ~np.isnan(ahead)]


def check_refused():
    python, complaint = itch_inputs.compile_source(PROGRAM.replace("label leaking  = minmax(base, full_sample)\n", LEAK))
    want = "cause : minmax(..., full_sample) at 9:17 uses the whole sample"
    if python is not None or want not in (complaint or ""):
        return ["the leaking scale as a feature should be refused with `%s`, and this came back:\n%s" % (want, complaint or python)]
    return []


def check_changed_future(run):
    """The first day with its future replaced after each cut. Returns
    (problems, cuts at which a known bar of the leaking scale changed)."""
    problems, moved = [], 0
    prices = walk(0)
    stamps = every_second(STEPS)
    bars = np.arange(BAR, STEPS * SECOND + 1, BAR, dtype="int64")
    (honest, leaking, _), _ = from_program(run, as_stream(stamps, prices), bars)
    for j, cut in enumerate(CUTS):
        changed = prices.copy()
        changed[cut:] = walk(1000 + j, STEPS - cut, start=prices[cut - 1])
        (honest_2, leaking_2, _), _ = from_program(run, as_stream(stamps, changed), bars)
        known = bars <= stamps[cut - 1]  # the bars that had ended by the last row left alone
        if not np.array_equal(honest[known], honest_2[known], equal_nan=True):
            problems.append("with the price changed after second %d, the honest scale changed at a bar that had ended" % cut)
        if not np.array_equal(leaking[known], leaking_2[known], equal_nan=True):
            moved += 1
        if np.array_equal(changed, prices):
            problems.append("the changed day for cut %d is the same day" % cut)
    return problems, moved


def summary(days, which, threshold):
    """One row of a table: (days with an entry, entries, mean return
    over the entries, its standard error, the t of the days' totals,
    the mean of the days' own means).

    The honest test is the days' totals. A day's total is a sum of
    returns, each of which was unknown when its entry was chosen, so for
    a rule that only uses the past it averages zero. The mean of the
    days' means is what the plan asked for and it does not: it divides
    each day by its number of entries, which nobody knows until the day
    is over. docs/26 has the account."""
    found = [entries(day[which], day[2], threshold) for day in days]
    totals = np.array([returns.sum() for returns in found])
    counts = np.array([len(returns) for returns in found])
    if not counts.sum():
        return (0, 0, float("nan"), float("nan"), float("nan"), float("nan"))
    each = totals.sum() / counts.sum()
    many = len(days) > 1
    # The error treats a day as one draw: entries inside a day overlap and are not separate evidence.
    error = (np.sqrt(len(days) / (len(days) - 1) * ((totals - each * counts) ** 2).sum()) / counts.sum()) if many else float("nan")
    spread = totals.std(ddof=1) / np.sqrt(len(days)) if many else float("nan")
    t = totals.mean() / spread if many and spread > 0 else float("nan")
    means = totals[counts > 0] / counts[counts > 0]
    return (int((counts > 0).sum()), int(counts.sum()), each, error, t, means.mean())


def table(title, days):
    """Print one table. `days` is a list of (honest, leaking, ahead)."""
    print(title)
    print("%-10s %-22s %13s %8s %18s %15s %12s %20s" % (
        "threshold", "scale", "days entered", "entries", "return per entry", "standard error", "t of totals", "mean of days' means"))
    rows = []
    for threshold in THRESHOLDS:
        for name, which in (("rows so far (honest)", 0), ("whole sample (leak)", 1)):
            row = summary(days, which, threshold)
            error = "%.4f%%" % (100 * row[3]) if row[3] == row[3] else "one day"
            t = "%.2f" % row[4] if row[4] == row[4] else "one day"
            print("%-10s %-22s %13d %8d %17.4f%% %15s %12s %19.4f%%" % (
                threshold, name, row[0], row[1], 100 * row[2], error, t, 100 * row[5]))
            rows.append((threshold, which) + row)
    return rows


def main():
    problems = check_refused()
    run = compiled_run()
    days = []
    stamps = every_second(STEPS)
    for seed in range(DAYS):
        found, _, honest, leaking, ahead = compare("invented day %d" % seed, run, stamps, walk(seed))
        problems += found
        days.append((honest, leaking, ahead))
    found, moved = check_changed_future(run)
    problems += found
    real = None
    try:
        import demo

        description, is_real, mid, _ = demo.data(invented=False)
        if is_real:
            # The program sees the same rows, moved so that they start where the invented days do.
            since = (mid.index - mid.index[0].floor("1min")).as_unit("ns").asi8
            found, _, honest, leaking, ahead = compare("the real day", run, since, mid.to_numpy())
            problems += found
            real = (description, (honest, leaking, ahead))
    except SystemExit:
        pass
    for problem in problems[:20]:
        print(problem)
    if problems:
        return 1

    print("The leaking scale is refused as a feature. Both scales, the entries and the returns equal a second route at every bar,")
    print("on %d invented days%s. With the first day changed after each of %d cuts, the honest scale never changed"
          % (DAYS, " and the real one" if real else "", len(CUTS)))
    print("at a bar that had ended, and the leaking scale changed at %d of %d." % (moved, len(CUTS)))
    print()
    rows = table("%d invented days of a price nothing can predict: enter where the scale is below the threshold, hold %d bars"
                 % (DAYS, AHEAD), days)
    for row in rows:
        threshold, which, t = row[0], row[1], row[6]
        if which == 0 and not abs(t) <= 2:
            print("the totals of the honest rule at %s are more than two standard errors from zero, which should not happen" % threshold)
            return 1
        if which == 1 and not t > 2:
            print("the leaking rule at %s is not clearly ahead on these days, and it was on every run before this one" % threshold)
            return 1
    if real:
        print()
        table("one real day, %s, as an anecdote: a single day cannot show what a rule is worth" % real[0], [real[1]])
    return 0


if __name__ == "__main__":
    sys.exit(main())
