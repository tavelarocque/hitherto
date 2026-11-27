#!/usr/bin/env python3
"""The whole idea in one run.

1. Three programs the compiler refuses, each with a feature that reads
   the future, and what it says about them.

2. What each refused feature would have been. The compiler lets a
   `label` look ahead, so the same expression declared as a label does
   compile. That gives the leaky series without writing any pandas by
   hand. Beside it goes the repaired feature, changed the way the
   compiler's hint says. Two things are measured for each:

     * its correlation with the price move over the next five seconds
     * at how many of twenty cut times a row already known by the cut
       changes when the data after the cut is changed

3. The accepted pipeline, compiled and run, with the same second test.

The data is Apple on 30 December 2019 when it has been exported into
demo/data/ (see scripts/export_itch.py), and one invented hour of a
random walk when it has not. A random walk has nothing to predict, which
makes it a fair place to see a leak: any correlation with the future
there was read, not earned.

Needs pandas, and pyarrow for the real day. Usage, from the repo root
after `dune build`:
    python3 scripts/demo.py              # the real day if it is there
    python3 scripts/demo.py --invented   # the invented hour
"""

import os
import subprocess
import sys

HERE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.dirname(HERE)
sys.path.insert(0, HERE)
sys.path.insert(0, os.path.join(ROOT, "runtime"))

try:
    import numpy as np
    import pandas as pd
except ImportError:
    print("pandas is not installed: python3 -m pip install pandas")
    sys.exit(2)

import demo_synthetic  # noqa: E402
import itch_inputs  # noqa: E402

LABEL = "label fwd_ret = lead(mid_1s, 5s) / mid_1s - 1\n"

# Each refused program, the feature in it that reads the future, and the
# one change that repairs it, taken from the compiler's own hint.
LEAKS = [
    {
        "file": "leak_window.hto",
        "feature": "smooth",
        "what": "a window centred on the present",
        "repair": ("rolling(ret_1s, 10s, centred, mean)", "rolling(ret_1s, 10s, trailing, mean)"),
        "repaired": "the same window, trailing",
    },
    {
        "file": "leak_bar.hto",
        "feature": "jump",
        "what": "bars stamped with their start time",
        "repair": ("bar(mid, 1s, last, at_start)", "bar(mid, 1s, last)"),
        "repaired": "the same bars, stamped at their end",
    },
    {
        "file": "leak_zscore.hto",
        "feature": "z",
        "what": "a z-score over the whole sample",
        "repair": ("zscore(flow_1s, full_sample)", "zscore(flow_1s, expanding)"),
        "repaired": "the same z-score, expanding",
    },
]


def source_of(file_name):
    with open(os.path.join(ROOT, "examples", file_name), encoding="utf-8") as f:
        return f.read()


def refusal(file_name):
    """What htoc prints for one of the example programs, run from examples/."""
    done = subprocess.run([itch_inputs.HTOC, file_name], capture_output=True, text=True,
                          cwd=os.path.join(ROOT, "examples"))
    return done.returncode, (done.stderr or done.stdout).rstrip("\n")


def as_label(src, feature):
    """The same program with one feature declared as a label instead."""
    old = "feature %s " % feature
    if src.count(old) != 1:
        raise ValueError("expected one declaration of feature `%s`" % feature)
    return src.replace(old, "label %s " % feature) + LABEL


def repaired(src, repair):
    old, new = repair
    if src.count(old) != 1:
        raise ValueError("expected to find `%s` once" % old)
    return src.replace(old, new) + LABEL


def changed_after(rng, series, cut):
    """The same rows up to the cut, other values after it, ending where it did."""
    stamps = series.index.asi8
    later = np.flatnonzero(stamps > cut)
    if not len(later):
        return series
    values = series.to_numpy(dtype="float64").copy()
    values[later] = values[later] * rng.uniform(0.5, 1.5, len(later)) + rng.uniform(-1, 1, len(later))
    return pd.Series(values, index=series.index)


CUTS = 20


def cut_times(rng, mid, cuts=CUTS):
    """Half the cuts fall anywhere in the data. The other half fall one
    nanosecond before a real row, so the first thing after the cut is
    something that changes. A feature that reads one second ahead shows
    nothing at a cut with no row in the second after it."""
    stamps = mid.index.asi8
    first, last = int(stamps[0]) + 120 * 10**9, int(stamps[-1]) - 120 * 10**9
    inside = stamps[(stamps > first) & (stamps < last)]
    chosen = []
    for number in range(cuts):
        if number % 2 and len(inside):
            chosen.append(int(inside[rng.integers(len(inside))]) - 1)
        else:
            chosen.append(int(rng.integers(first, last)))
    return chosen


def rows_changed(before, after, cut_time):
    """How many rows at or before the cut differ between two runs, and how many there are."""
    a, b = before[before.index <= cut_time], after[after.index <= cut_time]
    if not a.index.equals(b.index):
        both = a.index.union(b.index)
        a, b = a.reindex(both), b.reindex(both)
    x, y = a.to_numpy(dtype="float64"), b.to_numpy(dtype="float64")
    same = (x == y) | (np.isnan(x) & np.isnan(y))
    return int((~same).sum()), len(x)


def correlation(series, target):
    """Pearson correlation over the rows where both have a finite value, and how many those are."""
    both = pd.concat([series, target], axis=1, join="inner")
    both = both[np.isfinite(both).all(axis=1)]
    if len(both) < 3 or both.iloc[:, 0].std() == 0 or both.iloc[:, 1].std() == 0:
        return float("nan"), len(both)
    return float(both.iloc[:, 0].corr(both.iloc[:, 1])), len(both)


def data(invented=False):
    """(description, whether it is real, mid, flow)."""
    loaded = None
    if not invented:
        try:
            loaded = itch_inputs.load()
        except ImportError:
            loaded = None
    if loaded is not None:
        return "Apple on 30 December 2019, from NASDAQ TotalView-ITCH", True, loaded[0], loaded[1]
    mid, flow = demo_synthetic.invented_data(seed=0, seconds=3600)
    return "one invented hour of a random walk", False, mid, flow


def variants(leak):
    """The two programs measured for one refused feature: the feature kept
    as written but declared a label, and the feature repaired. Each is
    (kind, a function from the data to the feature's series and the label)."""
    src = source_of(leak["file"])
    made = []
    for kind, text, group in (
        ("refused", as_label(src, leak["feature"]), "labels"),
        ("repaired", repaired(src, leak["repair"]), "features"),
    ):
        code, message = itch_inputs.compile_source(text)
        if code is None:
            raise ValueError("htoc refused a program the demo expected it to accept:\n" + message)
        run = itch_inputs.load_run(code)

        def series(mid, flow, run=run, group=group):
            out = run(mid, flow)
            return out[group][leak["feature"]], out["labels"]["fwd_ret"]

        made.append((kind, series))
    return made


def measure(mid, flow, seed=0):
    """Everything section 2 prints: one entry per refused feature."""
    rng = np.random.default_rng(seed)
    futures = []
    for cut in cut_times(rng, mid):
        futures.append((pd.Timestamp(cut, tz="UTC"), changed_after(rng, mid, cut), changed_after(rng, flow, cut)))
    results = []
    for leak in LEAKS:
        entry = {"leak": leak, "rows": []}
        for kind, series_of in variants(leak):
            series, label = series_of(mid, flow)
            corr, used = correlation(series, label)
            shown = 0
            for cut_time, other_mid, other_flow in futures:
                again, _ = series_of(other_mid, other_flow)
                shown += rows_changed(series, again, cut_time)[0] > 0
            entry["rows"].append({"kind": kind, "correlation": corr, "rows_used": used,
                                  "cuts_changed": shown, "cuts": len(futures)})
        results.append(entry)
    return results


def accepted(mid, flow, seed=1):
    """The accepted pipeline on the data, and how many feature rows known
    by a cut changed under a different future, over all the cuts."""
    rng = np.random.default_rng(seed)
    code, message = itch_inputs.compile_source(source_of("pipeline_fill.hto"))
    if code is None:
        raise ValueError("htoc refused examples/pipeline_fill.hto:\n" + message)
    run = itch_inputs.load_run(code)
    out = run(mid, flow)
    changed = known = 0
    for cut in cut_times(rng, mid):
        cut_time = pd.Timestamp(cut, tz="UTC")
        again = run(changed_after(rng, mid, cut), changed_after(rng, flow, cut))
        for name, series in out["features"].items():
            c, k = rows_changed(series, again["features"][name], cut_time)
            changed, known = changed + c, known + k
    return out, changed, known


def main():
    if not os.path.exists(itch_inputs.HTOC):
        print("htoc is not built. Run `dune build` first.")
        return 2
    description, real, mid, flow = data(invented="--invented" in sys.argv[1:])

    print("1. Three programs the compiler refuses")
    print()
    for leak in LEAKS:
        code, message = refusal(leak["file"])
        if code == 0:
            print("htoc accepted %s, which it should refuse" % leak["file"])
            return 1
        line = [l for l in source_of(leak["file"]).split("\n") if leak["repair"][0] in l][0]
        print("   %s: %s" % (leak["file"], leak["what"]))
        print("       " + line.strip())
        for text in message.split("\n"):
            print("   " + text)
        print()

    print("2. What each refused feature would have been")
    print("   data: %s (%d mid-quote rows, %d trade rows)" % (description, len(mid), len(flow)))
    print()
    results = measure(mid, flow)
    print("   %-8s %-48s %-18s %s" % ("feature", "", "correlation with", "cuts at which a row"))
    print("   %-8s %-48s %-18s %s" % ("", "", "the next 5 seconds", "already known changed"))
    for entry in results:
        leak = entry["leak"]
        for row, label in zip(entry["rows"], ("refused: " + leak["what"], "repaired: " + leak["repaired"])):
            corr = "  n/a" if row["correlation"] != row["correlation"] else "%+.3f" % row["correlation"]
            print("   %-8s %-48s %-18s %s"
                  % (leak["feature"] if row["kind"] == "refused" else "", label, corr,
                     "%d of %d" % (row["cuts_changed"], row["cuts"])))
        print()
    print("   Each correlation is over the rows where the feature and the next five seconds")
    print("   both have a value, on one %s. It says nothing about profit."
          % ("day of one stock" if real else "invented hour"))
    print("   It shows which features were reading the answer.")
    print()

    print("3. The accepted pipeline: examples/pipeline_fill.hto")
    print()
    out, changed, known = accepted(mid, flow)
    for group in ("features", "labels"):
        for name, values in out[group].items():
            print("   %-8s %-10s %5d rows, %5d with a value"
                  % (group[:-1], name, len(values), int(values.notna().sum())))
    print("   over %d cuts, %d of %d feature rows known by the cut changed with a different future"
          % (CUTS, changed, known))
    table = pd.DataFrame({**out["features"], **out["labels"]})
    middle = len(table) // 2
    print()
    print("   eight seconds from the middle of the data:")
    for text in table.iloc[middle : middle + 8].to_string(float_format=lambda v: "%.6f" % v).split("\n"):
        print("   " + text)
    return 0 if changed == 0 else 1


if __name__ == "__main__":
    sys.exit(main())
