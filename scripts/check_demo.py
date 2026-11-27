#!/usr/bin/env python3
"""Check the numbers the demo prints, by a second route.

scripts/demo.py gets each refused feature by declaring it a label and
compiling it. This script reaches the same three series another way,
from what each leak actually is:

  * a ten-second window centred on t is the trailing window that ends
    five seconds later, so `smooth` is that trailing mean read five
    seconds early;
  * a one-second bar stamped at its start holds what the bar stamped at
    its end holds one second later, so `jump` is the next second's return;
  * a z-score over the whole sample is each value minus one mean, over
    one spread, both taken from every row of the day.

The first two are written in the language with `lead` and compiled. The
third is worked out here with exact sums. The forward return they are
correlated with comes from the hand-written pipeline, not from compiled
code, and the correlations are recomputed with numpy alone.

The demo's numbers must equal these. Its refused features must show a
changed row at one cut or more, and its repaired features and the
accepted pipeline at none.

Needs pandas. Runs on the invented hour always, and on the real day too
when it is in demo/data/. Usage, from the repo root after `dune build`:
    python3 scripts/check_demo.py
"""

import math
import os
import sys

HERE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.dirname(HERE)
sys.path.insert(0, HERE)
sys.path.insert(0, os.path.join(ROOT, "runtime"))

try:
    import numpy as np
    import pandas as pd  # noqa: F401
except ImportError:
    print("pandas is not installed: python3 -m pip install pandas")
    sys.exit(2)

import demo  # noqa: E402
import itch_inputs  # noqa: E402
import pipeline_by_hand  # noqa: E402

# The inputs and the four `let` lines every leak program starts with.
SHARED = "\n".join(demo.source_of("leak_window.hto").split("\n")[:7]) + "\n"
BY_IDENTITY = {
    "smooth": "label smooth = lead(rolling(ret_1s, 10s, trailing, mean), 5s)\n",
    "jump": "label jump = lead(ret_1s, 1s)\n",
}


def close(a, b):
    if a != a or b != b:
        return a != a and b != b
    return abs(a - b) <= 1e-12 + 1e-9 * max(abs(a), abs(b))


def whole_sample_z(flow):
    """(value - mean) / spread of the one-second flow, with the mean and
    spread of every present value, by exact sums."""
    flow_1s = flow.groupby(flow.index.ceil("1s")).sum().asfreq("1s")
    present = [float(v) for v in flow_1s.to_numpy() if v == v]
    mean = math.fsum(present) / len(present)
    spread = math.sqrt(math.fsum((v - mean) ** 2 for v in present) / (len(present) - 1))
    return (flow_1s - mean) / spread


def same_where_both_have_rows(name, got, want, edge=12):
    """Equal on every row both have, with at most a few rows that only one
    has. Those are at the two ends: a series read five seconds early
    starts five seconds before the other, and stops five seconds before."""
    both = got.index.intersection(want.index)
    alone = len(got.index.union(want.index)) - len(both)
    if alone > edge or not len(both):
        print("`%s`: %d rows are in one series and not the other" % (name, alone))
        return False
    for stamp, x, y in zip(both, got[both].to_numpy(dtype="float64"), want[both].to_numpy(dtype="float64")):
        if not close(x, y):
            print("`%s` at %s: the demo has %r, the second route has %r" % (name, stamp, x, y))
            return False
    return True


def plain_correlation(series, target):
    """Pearson correlation over rows where both are finite, with numpy alone."""
    theirs = dict(zip(target.index.asi8, target.to_numpy(dtype="float64")))
    pairs = [(x, theirs[t]) for t, x in zip(series.index.asi8, series.to_numpy(dtype="float64"))
             if t in theirs and math.isfinite(x) and math.isfinite(theirs[t])]
    if len(pairs) < 3:
        return math.nan
    xs, ys = np.array([p[0] for p in pairs]), np.array([p[1] for p in pairs])
    if xs.std() == 0 or ys.std() == 0:
        return math.nan
    return float(np.corrcoef(xs, ys)[0, 1])


def check(description, mid, flow):
    label = pipeline_by_hand.by_hand(mid, flow)["labels"]["fwd_ret"]
    results = demo.measure(mid, flow)
    for entry in results:
        leak = entry["leak"]
        name = leak["feature"]
        kinds = dict(demo.variants(leak))
        refused, their_label = kinds["refused"](mid, flow)
        fixed, _ = kinds["repaired"](mid, flow)

        if not same_where_both_have_rows("fwd_ret", their_label, label):
            return False
        if name in BY_IDENTITY:
            code, message = itch_inputs.compile_source(SHARED + BY_IDENTITY[name])
            if code is None:
                print("htoc refused the second route to `%s`:\n%s" % (name, message))
                return False
            second = itch_inputs.load_run(code)(mid, flow)["labels"][name]
        else:
            second = whole_sample_z(flow)
        if not same_where_both_have_rows(name, refused, second):
            return False

        for row, series in zip(entry["rows"], (second, fixed)):
            want = plain_correlation(series, label)
            if not close(row["correlation"], want):
                print("%s: the demo prints a correlation of %r for the %s `%s`, and the second route gives %r"
                      % (description, row["correlation"], row["kind"], name, want))
                return False
        shown = {row["kind"]: row["cuts_changed"] for row in entry["rows"]}
        if shown["refused"] == 0:
            print("%s: the refused `%s` never changed with a different future" % (description, name))
            return False
        if shown["repaired"] != 0:
            print("%s: the repaired `%s` changed with a different future at %d cuts"
                  % (description, name, shown["repaired"]))
            return False

    _, changed, known = demo.accepted(mid, flow)
    if changed != 0 or known == 0:
        print("%s: the accepted pipeline changed %d of %d rows known by the cut" % (description, changed, known))
        return False
    summary = "; ".join(
        "%s %+.3f against %+.3f" % (e["leak"]["feature"], e["rows"][0]["correlation"], e["rows"][1]["correlation"])
        for e in results
    )
    print("the demo's numbers hold on %s: %s (refused against repaired)" % (description, summary))
    return True


def main():
    if not os.path.exists(itch_inputs.HTOC):
        print("htoc is not built. Run `dune build` first.")
        return 2
    description, real, mid, flow = demo.data(invented=True)
    if not check(description, mid, flow):
        return 1
    description, real, mid, flow = demo.data()
    if real:
        if not check(description, mid, flow):
            return 1
    else:
        print("the real day is not in demo/data/, so only the invented hour was checked")
    return 0


if __name__ == "__main__":
    sys.exit(main())
