"""examples/many_stocks.hto written by hand in pandas and numpy, as a
second opinion.

The generated code keeps a panel as one Series for each stock and runs
each stock's pandas by itself, in time: it resamples, shifts timestamps
and uses windows measured in seconds. This version does what is usually
done by hand. It lays every stock out on one table, a row for every
second of the day and a column for every stock, and then works in rows:
shift by one row, a window of sixty rows, a mean along each row.

The two meet in the middle only if the table is treated the way the
language defines a panel, and three things about that are easy to get
wrong in a table:

  * A stock has no rows before its own first row. In a table it has a
    cell at every second, so "no row" has to be kept apart from "a row
    with no value". Each table here comes with a second table of the
    same shape that says which cells are rows.
  * A stock's bars run on to the end of the sample, whatever its own
    last trade was. In a table that comes for free.
  * A comparison across stocks at a second takes in only the stocks
    that are members of the universe then and have a value then.

Everything is returned the way the generated code returns it: a dict
from symbol to Series for a panel, with exactly the rows the language
says that stock has.

scripts/diff_panel.py compares this with the compiled program on real data.
"""

import numpy as np
import pandas as pd

SECOND = pd.Timedelta("1s")


def spread(returns, rows):
    """The standard deviation of the last `rows` rows of each column, from
    two values up, and exactly zero where they are all the same."""
    window = returns.rolling(rows, min_periods=2)
    return window.std().mask(window.max() == window.min(), 0.0)


def rank_of(values):
    """One row of values, missing where a stock is not in the group. Each
    stock's place from 0 for the smallest to 1 for the largest, the mean
    of the places for stocks that are level, and 0.5 for a group of one."""
    out = np.full(len(values), np.nan)
    there = ~np.isnan(values)
    group = values[there]
    if len(group) == 1:
        out[there] = 0.5
    elif len(group) > 1:
        below = (group[None, :] < group[:, None]).sum(axis=1)
        level = (group[None, :] == group[:, None]).sum(axis=1)
        out[there] = (below + (level + 1) / 2 - 1) / (len(group) - 1)
    return out


def by_hand(mid, flow, index, busiest=100):
    symbols = sorted(set(mid) | set(flow))
    # The sample ends at the last row of any input. Every stock's bars run
    # to the second that holds that moment.
    ends = [s.index[-1] for s in list(mid.values()) + list(flow.values()) + [index] if len(s)]
    starts = [s.index[0] for s in list(mid.values()) + list(flow.values()) if len(s)]
    last_bar = max(ends).ceil("1s")
    # A few spare seconds at each end, for the rows that a shift or a lead
    # puts just outside the bars themselves.
    grid = pd.date_range(min(starts).ceil("1s") - 6 * SECOND, last_bar + 2 * SECOND, freq="1s")
    if hasattr(grid, "as_unit"):
        grid = grid.as_unit("ns")
    bars = grid <= last_bar

    def table(make):
        return pd.DataFrame({k: make(k) for k in symbols}, index=grid, dtype="float64")

    def per_second(series, how):
        """A stock's rows gathered into the second each falls in."""
        grouped = series.groupby(series.index.ceil("1s"))
        return (grouped.last() if how == "last" else grouped.sum() if how == "sum" else grouped.count()).reindex(grid)

    empty = pd.Series(dtype="float64", index=grid[:0])
    # Which cells are rows: from the stock's first second to the last bar.
    mid_rows = table(lambda k: per_second(mid.get(k, empty), "count").notna().cummax().astype("float64")).astype(bool)
    mid_rows &= bars[:, None]
    flow_rows = table(lambda k: per_second(flow.get(k, empty), "count").notna().cummax().astype("float64")).astype(bool)
    flow_rows &= bars[:, None]

    # The last price in each second, carried over the quiet seconds.
    price = table(lambda k: per_second(mid.get(k, empty), "last")).ffill().where(mid_rows)
    ret = price / price.shift(1) - 1
    ret_rows = mid_rows | mid_rows.shift(1, fill_value=False)  # one more second at the end
    vol = spread(ret, 60)
    momentum = (ret.rolling(30, min_periods=1).mean() / vol).fillna(0.0).where(ret_rows)

    traded = table(lambda k: per_second(flow.get(k, empty), "sum")).fillna(0.0).where(flow_rows)
    imbalance = traded.rolling(10, min_periods=1).sum().where(flow_rows)

    # The index, read at each of a stock's seconds. A stock's first second
    # has no second before it, so its first index return is missing.
    level = per_second(index, "last").ffill()
    index_ret = level / level.shift(1) - 1
    index_ret = pd.DataFrame({k: index_ret for k in symbols}).where(mid_rows & mid_rows.shift(1, fill_value=False))
    excess = (ret - index_ret).where(ret_rows)

    fwd_ret = (price.shift(-5) / price - 1)
    fwd_rows = mid_rows | mid_rows.shift(-5, fill_value=False)  # five more seconds at the start

    # Who counts. `listed`: a price so far today. `busy`: the hundred with
    # the most trades in the last half hour, level stocks in order of name.
    listed = price.notna()
    count = table(lambda k: per_second(flow.get(k, empty), "count")).fillna(0.0).where(flow_rows)
    trades = count.rolling(1800, min_periods=1).sum().where(flow_rows)
    values = trades.to_numpy()
    busy = np.zeros(values.shape, dtype=bool)
    names = np.arange(len(symbols))
    for i in range(len(values)):
        there = ~np.isnan(values[i])
        if there.any():
            order = np.lexsort((names[there], -values[i][there]))[:busiest]
            busy[i, names[there][order]] = True

    in_market = ret.where(listed)
    highest, lowest = in_market.max(axis=1), in_market.min(axis=1)
    market = in_market.mean(axis=1).mask(highest == lowest, highest)
    relative = in_market.sub(market, axis=0).where(ret_rows)
    vs_market = ret.sub(market, axis=0).where(ret_rows)

    in_busy = imbalance.to_numpy().copy()
    in_busy[~busy] = np.nan
    strength = pd.DataFrame(
        np.array([rank_of(row) for row in in_busy]), index=grid, columns=symbols
    ).where(flow_rows)

    def panel(values, rows):
        return {k: values[k][rows[k].to_numpy()] for k in symbols if rows[k].any()}

    return {
        "features": {
            "momentum": panel(momentum, ret_rows),
            "imbalance": panel(imbalance, flow_rows),
            "excess": panel(excess, ret_rows),
            "relative": panel(relative, ret_rows),
            "vs_market": panel(vs_market, ret_rows),
            "strength": panel(strength, flow_rows),
        },
        "labels": {"fwd_ret": panel(fwd_ret, fwd_rows)},
    }
