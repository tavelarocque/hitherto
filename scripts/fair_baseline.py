#!/usr/bin/env python3
"""A fairer baseline for what a list of stocks made with hindsight knows.

scripts/demo_universe.py compares the whole-day list with two honest
lists that use the same test as it does: 20 seconds with a trade in the
last ten minutes. That is the strictest honest list there is. Someone
who could not use the whole day would loosen the test. This script
repeats the measurement with the test at 5, 10, 15 and 20 seconds, so
the whole-day list is compared with the best honest list and not with
one chosen to suit it.

For each test, examples/whole_day_universe.hto is compiled with that one
number changed, run on the exported day, and its three lists are checked
against a second count, as in demo_universe.py. Then:

  * Twelve correlations with the size of the next five-minute return:
    active now, active so far and the whole-day list at each test.
    Eight of the twelve are honest.
  * The gap: the whole-day list at 20, minus the best of the eight.
  * How sure the gap is. The stocks are drawn again with replacement
    2,000 times, and in each draw every correlation is worked out again
    and the best honest list is chosen again. Stocks are drawn and not
    minutes, because being on the whole-day list is a fact about a stock
    that does not change through the day.
  * One more honest row, kept out of the gap: the number behind the
    lists, in how many of the last 600 seconds the stock traded.

The table of four groups gets a second route here. `by_stock` works out
the lists, the prices and the returns again, one stock at a time, in
numpy, from the exported rows. It uses no pandas alignment and nothing
from the compiled program. Membership has to agree at every cell and the
table to twelve decimal places, at every test.

What was decided before the first run, and what the result was, is in
docs/22-a-fairer-baseline.md.

Needs the exported panel, pandas, numpy and pyarrow. Usage, from the
repo root after `dune build`:
    python3 scripts/export_panel.py        # once
    python3 scripts/fair_baseline.py
"""

import os
import sys

HERE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.dirname(HERE)
sys.path.insert(0, HERE)
sys.path.insert(0, os.path.join(ROOT, "runtime"))

try:
    import numpy as np
except ImportError as missing:
    print("this script needs numpy, pandas and pyarrow: %s" % missing)
    sys.exit(2)

import demo_universe  # noqa: E402
import itch_inputs  # noqa: E402

TESTS = (5, 10, 15, 20)  # seconds with a trade, out of the last 600
STRICT = demo_universe.NEEDED
WINDOW = demo_universe.WINDOW
AHEAD = 300  # seconds: the return measured is over the next five minutes
DRAWS = 2000
SEED = 20200130
CHECKED_DRAWS = 25  # how many of the draws are also worked out the long way
SECOND = 1_000_000_000
HONEST = ("now", "so_far")
NAMES = {"now": "active now", "so_far": "active so far", "ever": "the whole-day list"}


# --- the second route: one stock at a time, in numpy ---


def nanoseconds(index):
    return index.as_unit("ns").asi8


def second_holding(stamps):
    """The whole second each time falls in, counting a time on the second
    as belonging to it: 09:30:00.000 is second 09:30:00 and anything
    after it, up to and including 09:30:01.000, is second 09:30:01."""
    return -((-stamps) // SECOND)


def by_stock(mid, flow, needed):
    """Everything demo_universe.measure returns that the tables are made
    from, worked out again from the exported rows."""
    symbols = sorted(set(mid) | set(flow))
    firsts = {k: int(second_holding(nanoseconds(v.index)[:1])[0]) for k, v in mid.items() if len(v)}
    start = min(firsts.values())
    last = int(second_holding(np.array([max(
        int(nanoseconds(v.index)[-1]) for panel in (mid, flow) for v in panel.values() if len(v))]))[0])
    minutes = np.arange(start + 900, last - 600 + 1, 60)
    shape = (len(minutes), len(symbols))
    out = {key: np.zeros(shape, dtype=bool) for key in ("priced", "now", "so_far", "ever")}
    out["move"] = np.full(shape, np.nan)
    out["seconds"] = np.zeros(shape)
    out["minutes"], out["symbols"] = minutes, symbols
    for column, k in enumerate(symbols):
        marked = np.zeros(len(minutes), dtype=bool)
        if k in firsts:
            stamps, values = nanoseconds(mid[k].index), mid[k].to_numpy(dtype="float64")

            def price(at):
                # The last row at or before the end of second `at`, where
                # the stock has a bar for that second.
                found = np.searchsorted(stamps, at * SECOND, side="right") - 1
                found_value = np.where(found >= 0, values[np.maximum(found, 0)], np.nan)
                return np.where((at >= firsts[k]) & (at <= last), found_value, np.nan)

            here, there = price(minutes), price(minutes + AHEAD)
            out["priced"][:, column] = minutes >= firsts[k]
            out["move"][:, column] = np.abs(there / here - 1.0)
            marked = ~np.isnan(here)
        if k in flow and len(flow[k]):
            traded = np.unique(second_holding(nanoseconds(flow[k].index)[~np.isnan(flow[k].to_numpy(dtype="float64"))]))
            count = np.searchsorted(traded, minutes, side="right") - np.searchsorted(traded, minutes - WINDOW, side="right")
            out["seconds"][:, column] = count
            out["now"][:, column] = (count >= needed) & marked
            # The first second at which `needed` seconds with a trade fit
            # inside ten minutes: the earliest trade that is the last of
            # `needed` of them no more than 599 seconds apart.
            if len(traded) >= needed:
                last_of = traded[needed - 1:]
                met = last_of[last_of - traded[: len(traded) - needed + 1] <= WINDOW - 1]
                if len(met):
                    out["so_far"][:, column] = (minutes >= met[0]) & marked
                    out["ever"][:, column] = marked
    return out


def group_rows_by_stock(second):
    """The table of four groups, summed one stock at a time."""
    names = ("active now", "active earlier, not now", "on the list, not active yet", "never active that day")
    cells, total, moved = (np.zeros(4) for _ in range(3))
    for column in range(len(second["symbols"])):
        now, so_far, ever = (second[key][:, column] for key in ("now", "so_far", "ever"))
        move = second["move"][:, column]
        for g, members in enumerate((now, so_far & ~now, ever & ~so_far, second["priced"][:, column] & ~ever)):
            for row in np.flatnonzero(members):
                cells[g] += 1
                total[g] += move[row]
                moved[g] += move[row] > 0
    return [(names[g], cells[g] / len(second["minutes"]),
             total[g] / cells[g] if cells[g] else float("nan"),
             moved[g] / cells[g] if cells[g] else float("nan")) for g in range(4)]


def compare_routes(m, second, needed):
    """Problems, as text, where the second route disagrees with the first."""
    problems = []
    first_minutes = second_holding(nanoseconds(m["minutes"]))
    if not np.array_equal(first_minutes, second["minutes"]):
        return ["at %d: the two routes measure different minutes" % needed]
    if m["symbols"] != second["symbols"]:
        return ["at %d: the two routes have different stocks" % needed]
    for key, what in (("priced", "has a price"), ("now", "active now"), ("so_far", "active so far"), ("ever", "the whole-day list")):
        if not np.array_equal(m[key], second[key]):
            problems.append("at %d: `%s` differs between the two routes at %d cells" % (needed, what, int((m[key] != second[key]).sum())))
    if not np.array_equal(m["move"], second["move"], equal_nan=True):
        both = ~np.isnan(m["move"]) & ~np.isnan(second["move"])
        problems.append("at %d: the size of the next return differs between the two routes: missing in one and not the other at %d cells, largest difference %.3g"
                        % (needed, int((np.isnan(m["move"]) != np.isnan(second["move"])).sum()),
                           np.abs(m["move"][both] - second["move"][both]).max() if both.any() else 0.0))
    if not np.array_equal(m["seconds"], second["seconds"]):
        problems.append("at %d: the number of seconds traded differs between the two routes at %d cells" % (needed, int((m["seconds"] != second["seconds"]).sum())))
    if problems:
        return problems
    for one, two in zip(demo_universe.group_rows(m), group_rows_by_stock(second)):
        if one[0] != two[0] or not np.allclose(one[1:], two[1:], rtol=0, atol=1e-12, equal_nan=True):
            problems.append("at %d: the row for `%s` differs between the two routes: %r against %r" % (needed, one[0], one[1:], two[1:]))
    return problems


def refusal_is_tried(run, day, mid, flow, strict):
    """`measure` refuses a day on which a stock with a price has no return
    at a minute measured. The real day never sets that off, so it is set
    off here: one stock that is never on a list has every price blanked,
    and the day must then be refused, for that reason and no other."""
    quiet = [k for column, k in enumerate(strict["symbols"])
             if strict["priced"][0, column] and not strict["ever"][:, column].any()]
    if not quiet:
        return ["no stock is priced from the first minute and never on the whole-day list, so the refusal cannot be tried"]
    blanked = dict(mid)
    blanked[quiet[0]] = mid[quiet[0]] * np.nan
    found, _ = demo_universe.measure(run, day, blanked, flow, STRICT)
    if len(found) != 1 or not found[0].startswith(demo_universe.NO_RETURN):
        return ["with every price of %s blanked the day should be refused for having no return there, and this came back: %r" % (quiet[0], found)]
    return []


# --- correlations, and drawing the stocks again ---


def sums(x, have, move):
    """For one column of numbers: for each stock, what a correlation with
    `move` over that stock's cells is made of."""
    x = np.where(have, x, 0).astype("float64")
    y = np.where(have, move, 0.0)
    return np.stack([have.sum(axis=0).astype("float64"), x.sum(axis=0), (x * x).sum(axis=0), (x * y).sum(axis=0), y.sum(axis=0), (y * y).sum(axis=0)])


def correlation_of(total):
    """The correlation from six sums over cells: n, x, x squared, x times
    y, y, y squared. Works on one set of sums or on many at once."""
    n, sx, sxx, sxy, sy, syy = np.moveaxis(total, -1, 0) if total.ndim > 1 else total
    return (n * sxy - sx * sy) / np.sqrt((n * sxx - sx * sx) * (n * syy - sy * sy))


def main():
    days = itch_inputs.panel_days()
    if not days:
        print(itch_inputs.HOW_TO_EXPORT_PANEL)
        return 2
    runs = {needed: demo_universe.compiled(needed) for needed in TESTS}
    for day in days:
        mid, flow, _, description = itch_inputs.load_panel(day)
        measured, problems = {}, []
        for needed in TESTS:
            found, m = demo_universe.measure(runs[needed], day, mid, flow, needed)
            problems += ["at %d: %s" % (needed, problem) for problem in found]
            if not found:
                problems += compare_routes(m, by_stock(mid, flow, needed), needed)
                # Only what the tables below are made from is kept.
                measured[needed] = {key: m[key] for key in ("priced", "now", "so_far", "ever", "move", "seconds", "minutes", "symbols", "listed")}
        if not problems:
            problems += refusal_is_tried(runs[STRICT], day, mid, flow, measured[STRICT])
        for problem in problems:
            print("%s: %s" % (day, problem))
        if problems:
            return 1

        strict = measured[STRICT]
        have = strict["priced"]  # `measure` has checked that each of these cells has a return
        for needed in TESTS:
            m = measured[needed]
            assert np.array_equal(m["priced"], strict["priced"]) and np.array_equal(m["move"], strict["move"], equal_nan=True)
            assert np.array_equal(m["seconds"], strict["seconds"])

        # For every column of numbers, six sums for each stock.
        columns = {(needed, key): sums(measured[needed][key], have, strict["move"]) for needed in TESTS for key in ("now", "so_far", "ever")}
        columns["seconds"] = sums(strict["seconds"], have, strict["move"])
        whole = {name: correlation_of(per_stock.sum(axis=1)) for name, per_stock in columns.items()}
        # The sums must give the correlation numpy gives on the cells themselves.
        for name, per_stock in columns.items():
            cells = strict["seconds"] if name == "seconds" else measured[name[0]][name[1]]
            direct = demo_universe.correlation(cells, strict)
            if not abs(whole[name] - direct) <= 1e-12:
                print("%s: the correlation for %r from sums, %.15f, is not the one from the cells, %.15f" % (day, name, whole[name], direct))
                return 1

        stocks = len(strict["symbols"])
        if stocks != len(description["stocks"]):
            print("%s: %d stocks in the tables and %d in the export" % (day, stocks, len(description["stocks"])))
            return 1
        random = np.random.RandomState(SEED)
        drawn = random.randint(0, stocks, size=(DRAWS, stocks))
        times = np.stack([np.bincount(row, minlength=stocks) for row in drawn]).astype("float64")
        again = {name: correlation_of(times @ per_stock.T) for name, per_stock in columns.items()}
        # Two checks on the draws, since nothing else looks at them. Each
        # stock should come up about DRAWS times in all: the count is
        # binomial, and six standard deviations is the allowance.
        allowance = 6 * np.sqrt(DRAWS * stocks * (1 / stocks) * (1 - 1 / stocks))
        if np.abs(times.sum(axis=0) - DRAWS).max() > allowance:
            print("%s: some stock is drawn %d times too many or too few in %d draws" % (
                day, int(np.abs(times.sum(axis=0) - DRAWS).max()), DRAWS))
            return 1
        # And for the first few draws every correlation is worked out the
        # long way, from the cells of the stocks drawn, repeats and all.
        for draw in range(CHECKED_DRAWS):
            chosen = drawn[draw]
            for name in columns:
                cells = strict["seconds"] if name == "seconds" else measured[name[0]][name[1]]
                direct = np.corrcoef(cells[:, chosen][have[:, chosen]].astype("float64"), strict["move"][:, chosen][have[:, chosen]])[0, 1]
                if not abs(again[name][draw] - direct) <= 1e-12:
                    print("%s: in draw %d the correlation for %r from sums, %.15f, is not the one from the cells, %.15f"
                          % (day, draw, name, again[name][draw], direct))
                    return 1
        honest = [(needed, key) for needed in TESTS for key in HONEST]
        best = max(honest, key=lambda name: whole[name])
        best_again = np.max(np.stack([again[name] for name in honest]), axis=0)
        leak = (STRICT, "ever")

        def interval(values):
            return tuple(np.percentile(values, [2.5, 97.5]))

        minutes = strict["minutes"]
        print("%s, %d stocks, %d minutes from %s to %s UTC" % (
            day, stocks, len(minutes), minutes[0].strftime("%H:%M"), minutes[-1].strftime("%H:%M")))
        print("The test: a stock traded in at least this many of the last %d seconds." % WINDOW)
        print("Every list at every test equals a second count, and the tables below a second route.")
        print()
        print("correlation with the size of the next 5 minute return")
        print("%-6s %12s %15s %20s %30s %16s" % ("test", "active now", "active so far", "the whole-day list", "whole day minus so far", "on the list"))
        for needed in TESTS:
            low, high = interval(again[(needed, "ever")] - again[(needed, "so_far")])
            print("%-6d %+12.3f %+15.3f %+20.3f %+12.3f (%+.3f to %+.3f) %9d stocks" % (
                needed, whole[(needed, "now")], whole[(needed, "so_far")], whole[(needed, "ever")],
                whole[(needed, "ever")] - whole[(needed, "so_far")], low, high, measured[needed]["listed"]))
        print("seconds traded in the last %d, as a number: %+.3f" % (WINDOW, whole["seconds"]))
        print()
        print("the best of the eight honest lists: %s at %d, %+.3f" % (NAMES[best[1]], best[0], whole[best]))
        gap = whole[leak] - whole[best]
        low, high = interval(again[leak] - best_again)
        print("the gap, the whole-day list at %d minus the best honest list: %+.3f" % (STRICT, gap))
        print("  drawing the %d stocks again %d times and choosing the best honest list again each time: %+.3f to %+.3f"
              % (stocks, DRAWS, low, high))
        low, high = interval(again[leak] - again[best])
        print("  the same, keeping the honest list fixed as %s at %d: %+.3f to %+.3f" % (NAMES[best[1]], best[0], low, high))
        hindsight = [(needed, "ever") for needed in TESTS]
        best_leak = max(hindsight, key=lambda name: whole[name])
        low, high = interval(np.max(np.stack([again[name] for name in hindsight]), axis=0) - best_again)
        print("letting the whole-day list choose its test too (it takes %d): %+.3f (%+.3f to %+.3f)"
              % (best_leak[0], whole[best_leak] - whole[best], low, high))
        old = (STRICT, "so_far")
        low, high = interval(again[leak] - again[old])
        print("the gap as milestone 20 had it, against active so far at %d: %+.3f (%+.3f to %+.3f)" % (STRICT, whole[leak] - whole[old], low, high))
        # Why the gap closes: how much of what the strict whole-day list
        # names early is already on the loosest honest list.
        early = strict["ever"] & ~strict["so_far"]
        held = early & measured[TESTS[0]]["so_far"]
        print("the whole-day list at %d names %.1f stocks a minute before they are active, and %.1f of them (%.1f%%) are already active so far at %d"
              % (STRICT, early.sum() / len(minutes), held.sum() / len(minutes), 100 * held.sum() / early.sum(), TESTS[0]))
        print()
        print("the four groups at each test: stocks in the group, and the share whose price moves in the next 5 minutes")
        print("%-6s %20s %26s %30s %24s" % ("test", "active now", "active earlier, not now", "on the list, not active yet", "never active that day"))
        for needed in TESTS:
            rows = demo_universe.group_rows(measured[needed])
            print("%-6d %s" % (needed, " ".join("%*s" % (width, "%.1f, %.1f%%" % (row[1], 100 * row[3]))
                                                for width, row in zip((20, 26, 30, 24), rows))))
    return 0


if __name__ == "__main__":
    sys.exit(main())
