"""What finta's STOCHRSI leak does to a rule built on it, where the truth is known.

finta 1.3 scales RSI by the smallest and largest RSI of the whole table
(leakhunt/RESULTS.md). A public freqtrade strategy buys when that value is
below 0.2 and sells when it is above 0.8, on 15-minute bars. This script
runs that rule two ways on 200 invented paths of a price nothing can
predict:

- as backtested: finta's STOCHRSI called once on the whole table;
- as of each bar: the same formula with the smallest and largest RSI
  taken over the rows up to that bar, which is what it said at the time.

A rule that only uses the past makes nothing on such a price on average.
The plan, fixed before this was written, is in
docs/28-a-leak-in-a-library.md.

Needs finta, pandas and numpy. Usage: python leakhunt/stochrsi_measure.py
"""

import sys
import warnings

import numpy as np
import pandas as pd

try:
    from finta import TA
except ImportError:
    print("this script needs finta (pip install finta==1.3)")
    sys.exit(2)

warnings.filterwarnings("ignore")

PATHS = 200
BARS = 2_880  # 30 days of 15-minute bars
STEP = 0.3  # standard deviation of one bar's move, in price units, starting from 100
PERIOD = 14  # RSI period and stochastic period, the strategy's defaults
ENTER, EXIT = 0.2, 0.8
CHECKED_PATHS = 5  # paths on which every bar is checked against finta on the rows up to it
START = pd.Timestamp("2026-01-05 00:00:00", tz="UTC")


def prices(seed):
    """A price that starts at 100 and moves by a normal draw each bar. The
    price takes the steps, so its expected next value is its current one."""
    return 100.0 + np.cumsum(np.random.RandomState(seed).normal(0.0, STEP, BARS))


def table(close):
    index = START + pd.to_timedelta(np.arange(len(close)) * 15, unit="min")
    return pd.DataFrame({"open": close, "high": close, "low": close, "close": close, "volume": 1.0}, index=index)


def as_backtested(ohlc):
    return TA.STOCHRSI(ohlc, rsi_period=PERIOD, stoch_period=PERIOD).to_numpy(dtype="float64")


def as_of_each_bar(ohlc):
    """finta's formula with the range taken over the rows up to each bar.

    finta computes mean over the last PERIOD rows of (rsi - low) / (high - low),
    with one low and one high for the whole table. With the low and high as
    of bar t instead, that is (mean of the last PERIOD rsi - low_t) /
    (high_t - low_t), since they are the same for every row in the mean."""
    rsi = TA.RSI(ohlc, PERIOD)
    low, high = rsi.cummin(), rsi.cummax()
    with np.errstate(all="ignore"):
        return ((rsi.rolling(window=PERIOD).mean() - low) / (high - low)).to_numpy(dtype="float64")


def check_as_of(ohlc, value):
    """The direct formula against finta itself on the rows up to each bar.
    Returns the number of bars that disagree."""
    bad = 0
    for t in range(len(ohlc)):
        theirs = TA.STOCHRSI(ohlc.iloc[: t + 1], rsi_period=PERIOD, stoch_period=PERIOD).iloc[-1]
        ours = value[t]
        if np.isnan(theirs) != np.isnan(ours) or (not np.isnan(ours) and abs(theirs - ours) > 1e-12):
            bad += 1
    return bad


def trades_plainly(value, close):
    """The rule, bar by bar. Returns the list of (entry bar, exit bar) and
    each trade's return, worked out as it goes."""
    out, gains, held = [], [], None
    for t in range(len(value)):
        if held is None:
            if value[t] < ENTER:
                held = t
        elif value[t] > EXIT:
            out.append((held, t))
            gains.append(float(close[t]) / float(close[held]) - 1.0)
            held = None
    if held is not None:
        out.append((held, len(value) - 1))
        gains.append(float(close[-1]) / float(close[held]) - 1.0)
    return out, np.array(gains)


def trades_by_arrays(value, close):
    """The same rule from the lists of bars where it could enter and exit,
    with the returns taken from the prices in one step at the end."""
    with np.errstate(invalid="ignore"):
        enters, exits = np.flatnonzero(value < ENTER), np.flatnonzero(value > EXIT)
    out, after = [], -1
    while True:
        i = np.searchsorted(enters, after, side="right")
        if i == len(enters):
            break
        entry = enters[i]
        j = np.searchsorted(exits, entry, side="right")
        exit_ = exits[j] if j < len(exits) else len(value) - 1
        out.append((int(entry), int(exit_)))
        if j == len(exits):
            break
        after = exit_
    pairs = np.array(out, dtype=int).reshape(-1, 2)
    return out, close[pairs[:, 1]] / close[pairs[:, 0]] - 1


def summary(per_path):
    """Return per trade (all trades' returns over their number), its
    standard error with each path as one draw, the t of the paths' totals,
    the number of trades and of paths with one."""
    totals = np.array([r.sum() for r in per_path])
    counts = np.array([len(r) for r in per_path])
    each = totals.sum() / counts.sum()
    n = len(per_path)
    error = np.sqrt(n / (n - 1) * ((totals - each * counts) ** 2).sum()) / counts.sum()
    t = totals.mean() / (totals.std(ddof=1) / np.sqrt(n))
    return each, error, t, int(counts.sum()), int((counts > 0).sum())


def main():
    problems = []
    backtested, as_of = [], []
    entries_not_live = entries_all = 0
    checked = 0  # bars compared with finta on the rows up to them; a check that silently stops running is a failure
    bars_apart = bars_all = 0
    for seed in range(PATHS):
        close = prices(seed)
        if close.min() <= 0:
            problems.append("path %d reaches a price of zero or less" % seed)
            continue
        ohlc = table(close)
        a, b = as_backtested(ohlc), as_of_each_bar(ohlc)
        if seed < CHECKED_PATHS:
            bad = check_as_of(ohlc, b)
            checked += len(ohlc)
            if bad:
                problems.append("path %d: the as-of formula disagrees with finta on the rows up to the bar at %d bars" % (seed, bad))
        if not (np.isnan(a[-1]) and np.isnan(b[-1])) and abs(a[-1] - b[-1]) > 1e-12:
            problems.append("path %d: at the last bar the two versions should be the same, and are %r and %r" % (seed, a[-1], b[-1]))
        for value, store in ((a, backtested), (b, as_of)):
            (one, gains_one), (two, gains_two) = trades_plainly(value, close), trades_by_arrays(value, close)
            if one != two:
                problems.append("path %d: the two ways of finding trades disagree" % seed)
            elif not np.allclose(gains_one, gains_two, rtol=0, atol=1e-12):
                problems.append("path %d: the two ways of working out returns disagree" % seed)
            store.append(gains_one)
        found = trades_plainly(a, close)[0]
        entries_all += len(found)
        entries_not_live += sum(1 for entry, _ in found if not b[entry] < ENTER)
        both = ~np.isnan(a) & ~np.isnan(b)
        bars_all += int(both.sum())
        bars_apart += int((np.abs(a - b)[both] > 0.01).sum())
    if checked != CHECKED_PATHS * BARS:
        problems.append("only %d bars were checked against finta, and there should be %d" % (checked, CHECKED_PATHS * BARS))
    for problem in problems[:10]:
        print(problem)
    if problems:
        return 1

    print("The as-of version equals finta run on the rows up to each bar, at all %d bars of the first %d paths; the two ways"
          % (checked, CHECKED_PATHS))
    print("of finding trades agree on all %d paths.\n" % PATHS)
    print("%d invented paths of %d fifteen-minute bars, a price nothing can predict. Buy below %.1f, sell above %.1f."
          % (PATHS, BARS, ENTER, EXIT))
    print("%-26s %8s %14s %18s %16s %12s" % ("version", "trades", "paths traded", "return per trade", "standard error", "t of totals"))
    rows = {}
    for name, per_path in (("as of each bar (honest)", as_of), ("as backtested (finta)", backtested)):
        each, error, t, n, paths = summary(per_path)
        rows[name] = (each, error, t)
        print("%-26s %8d %14d %17.4f%% %15.4f%% %12.2f" % (name, n, paths, 100 * each, 100 * error, t))
    print()
    print("Of the backtest's %d entries, %d (%.1f%%) were made at a bar where the indicator, as it stood then, was not below %.1f."
          % (entries_all, entries_not_live, 100 * entries_not_live / entries_all, ENTER))
    print("At %.1f%% of %d bars the two versions differ by more than 0.01." % (100 * bars_apart / bars_all, bars_all))
    # Added after the first run, and not in the plan: the same paths, paired.
    paired = np.array([x.sum() - y.sum() for x, y in zip(backtested, as_of)])
    error = paired.std(ddof=1) / np.sqrt(len(paired))
    print("Added after the first run, not planned: backtested minus as-of, per path, %+.4f%% (standard error %.4f%%, t %.2f);"
          % (100 * paired.mean(), 100 * error, paired.mean() / error))
    print("the two trade identically on %d of %d paths." % (int((np.abs(paired) < 1e-15).sum()), len(paired)))
    if not abs(rows["as of each bar (honest)"][2]) <= 2:
        print("the honest version's totals are more than two standard errors from zero, which should not happen")
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
