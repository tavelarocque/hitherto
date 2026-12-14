"""examples/pipeline.hto written by hand in pandas, as a second opinion.

This is the same computation as the compiled program, reached by a
different road. The generated code works in time: it resamples, shifts
timestamps and uses windows measured in seconds. This version first puts
everything on a complete one-second grid and then works in rows: shift
by one row, a window of sixty rows. That is how this kind of feature is
usually written by hand, and it is where off-by-one mistakes usually
live, which makes it a useful thing to compare against.

It follows the language's stated meaning on two points where a quick
hand-written version often differs:

  * An aggregation ignores missing values and gives a result as soon as
    it has enough of them: one value for a mean or a sum, two for a
    standard deviation. Hence the explicit `min_periods`.
  * An empty bar is missing, including for `sum`.
  * Every stream's bars run to the bar that holds the end of the sample,
    the last row of either input, and not to that stream's own last row
    (docs/53).

`by_hand` is examples/pipeline.hto. `by_hand_carry` is
examples/pipeline_carry.hto, which differs in one line: a second with no
update keeps the last known mid-price instead of being missing.
`by_hand_fill` is examples/pipeline_fill.hto, which also counts a second
with no trade as zero flow and a quotient with no value as zero momentum.
`by_hand_enough` is examples/pipeline_enough.hto, which is the first
program with a spread that needs ten returns, taken over a minute and,
where a minute has too few, over ten minutes.

scripts/diff_itch.py compares each with its compiled program on real data.
"""

import numpy as np
import pandas as pd


def spread(returns, rows, at_least):
    """The standard deviation of the last `rows` rows, missing with fewer
    than `at_least` values among them."""
    window = returns.rolling(rows, min_periods=at_least)
    # Each window's spread is worked out from its own returns, two passes
    # with numpy. pandas' own rolling `std` keeps running sums, and when
    # the spread is thousands of times smaller than the returns (two
    # returns of 3.9012e-4 and 3.9027e-4 on CROX, 30 January 2020) that
    # loses about 1e-9 of it, more than the check allows. The runtime
    # works from each window's rows (docs/41), so this has to as well.
    spread = window.apply(lambda w: np.std(w[~np.isnan(w)], ddof=1), raw=True)
    # A window in which every return was the same has a spread of exactly
    # zero. pandas 3 can leave about 1e-11 there, and pandas 2 does not, so
    # it is set by hand. Found on the real day: see docs/12.
    return spread.mask(window.max() == window.min(), 0.0)


def seconds(bars, end, fill_value=np.nan):
    """`bars` on every whole second from its first to `end`."""
    return bars.reindex(pd.date_range(bars.index[0], end, freq="1s"), fill_value=fill_value)


def by_hand(mid, flow, carry=False, fill=False, enough=False):
    # A row at time u belongs to the one-second bar that ends at the first
    # whole second at or after u. Each stream's bars then run on, through
    # the seconds nothing fell in, to the second that holds the last row
    # of either input.
    end = max(mid.index[-1], flow.index[-1]).ceil("1s")
    mid_1s = seconds(mid.groupby(mid.index.ceil("1s")).last(), end)
    if carry:
        mid_1s = mid_1s.ffill()
    flow_1s = flow.groupby(flow.index.ceil("1s")).sum()
    # The seconds added are the ones with no trade: missing, or zero flow.
    flow_1s = seconds(flow_1s, end, 0.0) if fill else seconds(flow_1s, end)

    ret_1s = mid_1s / mid_1s.shift(1) - 1
    if enough:
        # Ten returns or no spread, and ten minutes where one minute has too few.
        fast, slow = spread(ret_1s, 60, 10), spread(ret_1s, 600, 10)
        vol_60 = fast.where(fast.notna(), slow)
    else:
        vol_60 = spread(ret_1s, 60, 2)

    momentum = ret_1s.rolling(30, min_periods=1).mean() / vol_60
    if fill:
        momentum = momentum.where(momentum.notna(), 0.0)
    imbalance = flow_1s.rolling(10, min_periods=1).sum()
    fwd_ret = mid_1s.shift(-5) / mid_1s - 1
    return {
        "features": {"momentum": momentum, "imbalance": imbalance},
        "labels": {"fwd_ret": fwd_ret},
    }


def by_hand_carry(mid, flow):
    return by_hand(mid, flow, carry=True)


def by_hand_fill(mid, flow):
    return by_hand(mid, flow, carry=True, fill=True)


def by_hand_enough(mid, flow):
    return by_hand(mid, flow, enough=True)
