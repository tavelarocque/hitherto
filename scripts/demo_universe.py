#!/usr/bin/env python3
"""What a list of stocks made with hindsight knows: examples/whole_day_universe.hto
on the real stocks that scripts/export_panel.py wrote.

The program makes three lists from the same trades. `active_now` holds,
at each second, the stocks that have traded in at least 20 different
seconds of the last ten minutes. `active_so_far` holds those that have
met that test at some point up to then. `active_ever` holds, at every
second, the stocks that meet it at some point in the day. The third is
what a liquidity filter gives when it is run over the whole day and
used from the open. The type checker refuses it in a feature.

This script measures what the refused list is worth:

  * Once a minute, from fifteen minutes after the open to ten minutes
    before the close, every stock with a price is put in one of four
    groups: active now; active earlier today and not now; on the
    whole-day list and not active yet; never active that day.
  * For each group: how many stocks it holds on average, and what its
    stocks do over the next five minutes, as the mean size of the
    return and as the share of stocks whose price moves at all.
  * Across every stock and minute together: how well being on each list
    goes with the size of the next five-minute return, as a correlation.

The third group is the leak. Its stocks are on the whole-day list for
one reason only: something they have not done yet.

How this was arrived at, since it matters for how far to trust it. The
measurement was written down before the first run with two lists and
three groups: active now, on the whole-day list only, on neither. The
first run showed that the middle group mixed two things: stocks that
had been active earlier in the day, which anyone could have known, and
stocks that had not been active yet. So the honest list of stocks active
so far was added, and the middle group was split in two. That was the
only change, and it was made after seeing the first numbers.

Before any of that, both lists are counted a second way, on one table
with a column for each stock, and must equal what the compiled program
returns at every second. So the numbers are about the lists the program
describes and not about a mistake in running it.

One day and 200 stocks. A correlation with the size of a move is not a
profit, and the 200 were themselves chosen with hindsight: each traded
at least once that day.

Needs the exported panel, pandas, numpy and pyarrow. Usage, from the
repo root after `dune build`:
    python3 scripts/export_panel.py        # once
    python3 scripts/demo_universe.py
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
    print("this script needs numpy, pandas and pyarrow: %s" % missing)
    sys.exit(2)

import itch_inputs  # noqa: E402

PROGRAM = "whole_day_universe.hto"
NEEDED = 20  # seconds with a trade
WINDOW = 600  # out of the last this many
NO_RETURN = "a stock with a price has no return over the next five minutes"


def table(panel, grid):
    """A panel as one table: a row for each time in `grid`, a column for
    each stock, missing where a stock has no row or no value."""
    return pd.DataFrame({k: v.reindex(grid) for k, v in sorted(panel.items())}, index=grid, dtype="float64")


def lists_by_hand(mid, flow, grid, needed=NEEDED, with_counts=False):
    """The two lists counted on one table, without the compiled program.
    Returns two tables of True and False: on the honest list, and on the
    whole-day list. Then a table of which stocks have a price yet, and,
    when asked, the count behind the lists: in how many of the last 600
    seconds each stock traded."""
    symbols = sorted(set(mid) | set(flow))
    traded = pd.DataFrame(
        {k: flow[k].groupby(flow[k].index.ceil("1s")).size().reindex(grid) if k in flow
         else pd.Series(np.nan, index=grid) for k in symbols},
        index=grid, dtype="float64",
    )
    seconds = traded.notna().astype("float64").rolling(WINDOW, min_periods=1).sum()
    now = seconds >= needed
    ever = pd.DataFrame(np.broadcast_to(now.any(axis=0).to_numpy(), now.shape), index=grid, columns=symbols)
    priced = pd.DataFrame(
        {k: mid[k].groupby(mid[k].index.ceil("1s")).size().reindex(grid).notna().cummax() if k in mid
         else pd.Series(False, index=grid) for k in symbols},
        index=grid,
    ).astype(bool)
    if with_counts:
        return now & priced, ever & priced, priced, seconds
    return now & priced, ever & priced, priced


def compiled(needed=NEEDED):
    """The `run` function htoc generates for the program, with the test
    set to `needed` seconds with a trade. At 20 that is the file as it
    stands. At any other number, one number in its text is changed
    first, and the changed program goes through the compiler like any
    other."""
    if needed == NEEDED:
        code = itch_inputs.compile_pipeline(PROGRAM)
    else:
        with open(os.path.join(ROOT, "examples", PROGRAM), encoding="utf-8") as f:
            text = f.read()
        old = "trailing, count, %d)" % NEEDED
        if text.count(old) != 1:
            raise SystemExit("examples/%s no longer holds its test as `%s` exactly once" % (PROGRAM, old))
        code, message = itch_inputs.compile_source(text.replace(old, "trailing, count, %d)" % needed))
        if code is None:
            raise SystemExit("htoc rejected examples/%s with the test set to %d:\n%s" % (PROGRAM, needed, message))
    namespace = {}
    exec(compile(code, "generated.py", "exec"), namespace)
    return namespace["run"]


def measure(run, day, mid, flow, needed=NEEDED):
    """Run the compiled program on one day and check its three lists
    against a second count. Returns (problems, what was measured). The
    second is a dict of tables with a row for each minute measured and a
    column for each stock: on each list, has a price, and the size of
    the next five-minute return. It is None when there are problems."""
    result = run(mid, flow)
    n_now, n_ever = result["features"]["n_now"], result["labels"]["n_ever"]
    grid = n_now.index
    on_now = table(result["features"]["on_now"], grid).notna()
    on_so_far = table(result["features"]["on_so_far"], grid).notna()
    on_ever = table(result["labels"]["on_ever"], grid).notna()
    fwd = table(result["labels"]["fwd_5min"], grid)

    # The two lists, counted again by hand, must be the compiled ones.
    hand_now, hand_ever, priced, seconds = lists_by_hand(mid, flow, grid, needed, with_counts=True)
    hand_now, hand_ever = hand_now.reindex(columns=on_now.columns), hand_ever.reindex(columns=on_now.columns)
    problems = []
    if not on_now.equals(hand_now):
        problems.append("the honest list differs from a second count at %d cells" % int((on_now != hand_now).to_numpy().sum()))
    if not on_so_far.equals(hand_now.cummax() & hand_ever):
        problems.append("the list of stocks active so far differs from a second count at %d cells"
                        % int((on_so_far != (hand_now.cummax() & hand_ever)).to_numpy().sum()))
    if not on_ever.equals(hand_ever):
        problems.append("the whole-day list differs from a second count at %d cells" % int((on_ever != hand_ever).to_numpy().sum()))
    if not np.array_equal(n_now.to_numpy(), on_now.sum(axis=1).to_numpy(dtype="float64")):
        problems.append("`n_now` is not the number of stocks marked on the honest list")
    if not np.array_equal(n_ever.to_numpy(), on_ever.sum(axis=1).to_numpy(dtype="float64")):
        problems.append("`n_ever` is not the number of stocks marked on the whole-day list")
    if problems:
        return problems, None

    # Once a minute, away from the two ends of the session.
    first, last = grid[0] + pd.Timedelta("15min"), grid[-1] - pd.Timedelta("10min")
    minutes = grid[(grid >= first) & (grid <= last)][::60]
    # Every stock with a price at a minute measured has a price five
    # minutes later, on the day this was written for. The tables below
    # count on that. A day where it fails is refused, since nothing here
    # has been tried on one.
    unknown = int((priced.reindex(columns=on_now.columns).loc[minutes].to_numpy() & fwd.loc[minutes].isna().to_numpy()).sum())
    if unknown:
        return [NO_RETURN + " at %d of the cells measured, and these tables have not been tried on such a day" % unknown], None
    return [], {
        "grid": grid,
        "minutes": minutes,
        "symbols": list(on_now.columns),
        "priced": priced.reindex(columns=on_now.columns).loc[minutes].to_numpy(),
        "now": on_now.loc[minutes].to_numpy(),
        "so_far": on_so_far.loc[minutes].to_numpy(),
        "ever": on_ever.loc[minutes].to_numpy(),
        "move": fwd.loc[minutes].abs().to_numpy(),
        "seconds": seconds.reindex(columns=on_now.columns).loc[minutes].to_numpy(),
        "listed": int(on_ever.any(axis=0).sum()),
        "n_now": n_now,
        "n_ever": n_ever,
        "on_so_far": on_so_far,
    }


def groups_of(m):
    """The four groups every stock with a price falls into at each minute."""
    now, so_far, ever, priced = m["now"], m["so_far"], m["ever"], m["priced"]
    assert not (now & ~so_far).any() and not (so_far & ~ever).any()  # each list holds the one before
    return [
        ("active now", now),
        ("active earlier, not now", so_far & ~now),
        ("on the list, not active yet", ever & ~so_far),
        ("never active that day", priced & ~ever),
    ]


def group_rows(m):
    """For each group: its name, its mean number of stocks, the mean size
    of the next five-minute return, and the share of its stocks that move."""
    rows = []
    for name, members in groups_of(m):
        values = m["move"][members]
        rows.append((name, members.sum() / len(m["minutes"]),
                     values.mean() if len(values) else float("nan"),
                     (values > 0).mean() if len(values) else float("nan")))
    return rows


def correlation(members, m):
    """How well a column of numbers for each stock and minute goes with
    the size of the next five-minute return, over the cells where the
    stock has a price."""
    have = m["priced"]
    return np.corrcoef(members[have].astype("float64"), m["move"][have])[0, 1]


def main():
    days = itch_inputs.panel_days()
    if not days:
        print(itch_inputs.HOW_TO_EXPORT_PANEL)
        return 2
    run = compiled()
    for day in days:
        mid, flow, _, description = itch_inputs.load_panel(day)
        problems, m = measure(run, day, mid, flow)
        for problem in problems:
            print("%s: %s" % (day, problem))
        if problems:
            return 1
        grid, minutes, n_now, n_ever, on_so_far = m["grid"], m["minutes"], m["n_now"], m["n_ever"], m["on_so_far"]
        now, so_far, ever = m["now"], m["so_far"], m["ever"]
        print("%s, %d stocks, %d minutes from %s to %s UTC" % (
            day, len(description["stocks"]), len(minutes), minutes[0].strftime("%H:%M"), minutes[-1].strftime("%H:%M")))
        print("%d stocks are on the whole-day list. They are on it from the open." % m["listed"])
        print()
        print("%-28s %10s %22s %20s" % ("group", "stocks", "mean |5 min return|", "share that move"))
        for name, stocks, mean, share in group_rows(m):
            print("%-28s %10.1f %21.3f%% %19.1f%%" % (name, stocks, 100 * mean, 100 * share))
        print()
        for name, members in (("active now", now), ("active so far", so_far), ("the whole-day list", ever)):
            print("correlation of %-19s with the size of the next 5 minute return: %+.3f" % (name, correlation(members, m)))
        print()
        for clock in ("15:00", "17:00", "20:00"):
            at = pd.Timestamp("%s %s" % (day, clock), tz="UTC")
            if at in grid:
                print("at %s UTC: %3d active now, %3d active so far, %3d on the whole-day list, %3d with a price"
                      % (clock, int(n_now[at]), int(on_so_far.loc[at].sum()), int(n_ever[at]),
                         int(priced_at(mid, at))))
    return 0


def priced_at(mid, at):
    return sum(1 for v in mid.values() if len(v) and v.index[0] <= at)


if __name__ == "__main__":
    sys.exit(main())
