#!/usr/bin/env python3
"""Purged cross-validation: the changed-test test.

`hitherto.PurgedSplit` promises that no training row it keeps reads an
input row stamped from the start of the test fold to the end of what the
fold's labels read (b + ahead). This checks the promise the way the lag
rule is checked, by changing the data and watching what moves:

  1. For each program, scheme and fold, every input row stamped in that
     stretch is changed: values rewritten, about a third of the rows
     deleted and new rows added (a symbol's first and last rows are kept,
     so no bar appears or disappears for that reason alone). The program
     is run again and every training row the split kept must come out
     identical, value for value, with missing values in the same places.
     This holds for k-fold too, because the runtime works every rolling
     sum, mean and spread out from the window's own rows (docs/41).
  2. The purge is not idle: rows next to the fold that the split dropped
     do change, so a split that kept them would have failed (1).
  3. `PurgedSplit.check` passes every split PurgedSplit makes and refuses
     the splits people usually make by hand: contiguous blocks with no gap
     (what TimeSeriesSplit gives) and shuffled k-fold.
  4. reach() on one small program per step matches the number worked out
     by hand.
  5. Planted bugs: seven wrong versions of the reach analysis, the purge or
     the check. Each must make one of the above fail.

Run from the repository: python3 scripts/check_purged_cv.py
"""

import contextlib
import os
import sys

import numpy as np
import pandas as pd

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT)
sys.path.insert(0, os.path.join(ROOT, "runtime"))
sys.path.insert(0, os.path.join(ROOT, "scripts"))

import hitherto  # noqa: E402
from hitherto import splits  # noqa: E402
from check_ocaml_panels import invented_panel, invented_stream  # noqa: E402

SEC = 1_000_000_000

PANEL_FINITE = """
input mid  : Panel[event, lag 0ms]
input flow : Panel[event, lag 0ms]
let mid_1s   = bar(mid, 1s, last)
let ret_1s   = mid_1s / shift(mid_1s, 1s) - 1
let flow_1s  = fill(bar(flow, 1s, sum), 0)
let trades   = rolling(bar(flow, 1s, count), 20s, trailing, sum)
let busy     = top(trades, 3)
feature mom      = rolling(ret_1s, 30s, trailing, mean)
feature imb      = rolling(flow_1s, 10s, trailing, sum)
feature strength = across(imb, busy, rank)
label   fwd_ret  = lead(mid_1s, 5s) / mid_1s - 1
"""

# An asof and nothing else unbounded: the planted bug that calls asof
# bounded can only show here.
PANEL_ASOF = """
input mid  : Panel[event, lag 0ms]
input flow : Panel[event, lag 0ms]
let clock   = bar(mid, 1s, count)
let mid_1s  = asof(clock, mid)
let ret_1s  = mid_1s / shift(mid_1s, 1s) - 1
let flow_1s = fill(bar(flow, 1s, sum), 0)
feature mom = rolling(ret_1s, 10s, trailing, mean)
feature imb = rolling(flow_1s, 5s, trailing, sum)
label   fwd_ret = lead(mid_1s, 3s) / mid_1s - 1
"""


def programs():
    """name: (program, inputs). Panels come from invented_panel, in which
    symbols start late, stop early and trade rarely."""
    mid_s, flow_s = invented_stream(42)
    mid_p, flow_p, index_p = invented_panel(7)
    stream_in = {"mid": mid_s, "flow": flow_s}
    panel_in = {"mid": mid_p, "flow": flow_p}
    return {
        "pipeline": (hitherto.compile_file(os.path.join(ROOT, "examples", "pipeline.hto")), stream_in),
        "pipeline_fill": (hitherto.compile_file(os.path.join(ROOT, "examples", "pipeline_fill.hto")), stream_in),
        "many_stocks": (hitherto.compile_file(os.path.join(ROOT, "examples", "many_stocks.hto")),
                        dict(panel_in, index=index_p)),
        "panel_finite": (hitherto.compile(PANEL_FINITE, "panel_finite"), panel_in),
        "panel_asof": (hitherto.compile(PANEL_ASOF, "panel_asof"), panel_in),
    }


def _changed_series(s, lo, hi, rng):
    if len(s) < 3:
        return s
    t = s.index.as_unit("ns").asi8
    inside = (t >= lo) & (t <= hi)
    inside[0] = inside[-1] = False  # the first and last rows stay as they are
    values = s.to_numpy(dtype="float64").copy()
    whole = bool(np.all(values == np.round(values)))  # share counts stay whole numbers, as real ones are
    k = int(inside.sum())
    if k:
        if whole:
            values[inside] = rng.choice(values, size=k) * rng.integers(1, 4, size=k)
        else:
            values[inside] = values[inside] * rng.uniform(0.7, 1.4, size=k) + rng.normal(0, 1.0, size=k)
    out = pd.Series(values, index=s.index)
    drop = inside & (rng.random(len(s)) < 0.33)
    out = out[~drop]
    start, stop = max(lo, int(t[0]) + 1), min(hi, int(t[-1]) - 1)
    if stop > start:
        n_new = max(1, k // 2)
        new_t = np.unique(rng.integers(start, stop, size=n_new))
        scale = 1.0 if whole else rng.uniform(0.8, 1.2, size=len(new_t))
        new = pd.Series(rng.choice(values, size=len(new_t)) * scale,
                        index=pd.to_datetime(new_t).tz_localize(s.index.tz) if s.index.tz else pd.to_datetime(new_t))
        new = new[~new.index.isin(out.index)]
        out = pd.concat([out, new]).sort_index()
    return out


def changed(inputs, lo, hi, seed):
    """The inputs with every row stamped from lo to hi changed."""
    rng = np.random.default_rng(seed)
    out = {}
    for name, value in inputs.items():
        if isinstance(value, dict):
            out[name] = {sym: _changed_series(s, lo, hi, rng) for sym, s in value.items()}
        else:
            out[name] = _changed_series(value, lo, hi, rng)
    return out


def same(a, b):
    """Two tables equal value for value, with missing values in the same places."""
    if not a.index.equals(b.index):
        return False
    x, y = a.to_numpy(dtype="float64"), b.to_numpy(dtype="float64")
    return bool(np.array_equal(x, y, equal_nan=True))


def fold_bounds(X, test):
    t = splits._times(X)[test]
    return int(t.min()), int(t.max())


def differ(a, b, tol):
    """Rows of two arrays that differ: exactly, or by more than a relative tol."""
    if tol == 0:
        return ~np.all(np.isclose(a, b, rtol=0, atol=0, equal_nan=True), axis=1)
    both_nan = np.isnan(a) & np.isnan(b)
    close = np.abs(a - b) <= tol * np.maximum(np.abs(a), np.abs(b)) + 1e-12
    return ~np.all(both_nan | close, axis=1)


# Kept rows must match to the last bit, in k-fold as in walk-forward. That
# holds because the runtime works each rolling sum, mean and spread out
# from the window's own rows (hto_rt.rolling_window). With pandas' own
# rolling sums, which carry rounding forward from every earlier row, k-fold
# rows after a fold moved by up to 3.4e-11 here; set this to 1e-9 to run
# the check against such a runtime.
TOL_KFOLD = 0


def changed_test(prog, inputs, scheme, folds=4, seed=0, quiet=False):
    """(kept rows checked, kept rows changed, dropped rows changed, dropped rows,
    largest relative change of a kept value) over every fold."""
    tol = 0 if scheme == "walk_forward" else TOL_KFOLD
    worst = 0.0
    base = hitherto.frame(prog.run(**inputs), dropna=False)
    X = base.dropna()
    cv = hitherto.PurgedSplit(prog, folds, scheme=scheme)
    times = splits._times(X)
    kept_n = kept_bad = dropped_bad = dropped_n = 0
    for i, (train, test) in enumerate(cv.split(X)):
        a, b = fold_bounds(X, test)
        lo, hi = a, b + int(cv.ahead)
        after = hitherto.frame(prog.run(**changed(inputs, lo, hi, seed * 100 + i)), dropna=False)
        rows = X.index[train]
        kept_n += len(rows)
        mine = base.loc[rows].to_numpy(float)
        theirs = after.reindex(rows).to_numpy(float)
        bad = differ(mine, theirs, tol)
        with np.errstate(all="ignore"):
            rel = np.abs(mine - theirs) / np.maximum(np.abs(mine), np.abs(theirs))
        rel = rel[np.isfinite(rel)]
        worst = max(worst, float(rel.max()) if len(rel) else 0.0)
        kept_bad += int(bad.sum())
        if bad.any() and not quiet:
            print("    fold %d: %d kept rows changed, first at %s" % (i, int(bad.sum()), rows[np.flatnonzero(bad)[0]]))
        # Rows the purge dropped next to the fold: in neither set, and on the side the scheme trains on.
        in_neither = np.ones(len(X), bool)
        in_neither[train] = False
        in_neither[test] = False
        if scheme == "walk_forward":
            near = in_neither & (times < a)
        else:
            near = in_neither & ((times < a) | (times > b))
        near_rows = X.index[near]
        dropped_n += len(near_rows)
        if len(near_rows):
            d = differ(base.loc[near_rows].to_numpy(float), after.reindex(near_rows).to_numpy(float), TOL_KFOLD)
            dropped_bad += int(d.sum())
    return kept_n, kept_bad, dropped_bad, dropped_n, worst


SCHEMES = {
    "pipeline": ("walk_forward", "kfold"),
    "pipeline_fill": ("walk_forward",),
    "many_stocks": ("walk_forward",),
    "panel_finite": ("walk_forward", "kfold"),
    "panel_asof": ("walk_forward",),
}


def run_changed_tests(progs, which=None, quiet=False):
    """True when every kept row stayed the same."""
    ok = True
    for name, (prog, inputs) in progs.items():
        if which and name not in which:
            continue
        schemes = SCHEMES[name]
        # A planted bug can make k-fold possible where it was refused.
        if "kfold" not in schemes:
            try:
                hitherto.PurgedSplit(prog, 4, scheme="kfold")
                schemes = schemes + ("kfold",)
            except hitherto.LeakySplit:
                pass
        for scheme in schemes:
            kept_n, kept_bad, dropped_bad, dropped_n, worst = changed_test(prog, inputs, scheme, quiet=quiet)
            if not quiet:
                print("  %-13s %-12s kept %6d rows, %d changed (largest relative move %.1e); "
                      "dropped %5d next to the folds, %d of them changed"
                      % (name, scheme, kept_n, kept_bad, worst, dropped_n, dropped_bad))
            if kept_bad:
                ok = False
            elif dropped_bad == 0 and not quiet:
                print("    the purge looks idle here: nothing it dropped changed")
    return ok


def contiguous_blocks(X, n):
    """Blocks by time with no gap: what TimeSeriesSplit gives."""
    times = splits._times(X)
    unique = np.unique(times)
    blocks = np.array_split(unique, n + 1)
    for k in range(1, n + 1):
        test = np.flatnonzero((times >= blocks[k][0]) & (times <= blocks[k][-1]))
        train = np.flatnonzero(times < blocks[k][0])
        yield train, test


def shuffled_kfold(X, n, seed=0):
    rng = np.random.default_rng(seed)
    order = rng.permutation(len(X))
    for part in np.array_split(order, n):
        test = np.sort(part)
        train = np.setdiff1d(np.arange(len(X)), test)
        yield train, test


def run_check_tests(progs, quiet=False):
    ok = True
    for name in ("pipeline", "many_stocks", "panel_finite"):
        prog, inputs = progs[name]
        X = hitherto.frame(prog.run(**inputs))
        for scheme in SCHEMES[name]:
            cv = hitherto.PurgedSplit(prog, 4, scheme=scheme)
            for train, test in cv.split(X):
                try:
                    cv.check(X, train, test)
                except hitherto.LeakySplit as e:
                    ok = False
                    if not quiet:
                        print("  %s %s: check refused PurgedSplit's own split: %s" % (name, scheme, e))
        cv = hitherto.PurgedSplit(prog, 4)
        for label, gen in (("contiguous", contiguous_blocks(X, 4)), ("shuffled", shuffled_kfold(X, 4))):
            refused = 0
            message = ""
            for train, test in gen:
                try:
                    cv.check(X, train, test)
                except hitherto.LeakySplit as e:
                    refused += 1
                    message = message or str(e)
            if not quiet:
                print("  %-13s %-10s splits refused by check: %d of 4" % (name, label, refused))
            if refused != 4:
                ok = False
        if name == "pipeline" and not quiet:
            print("    e.g. " + message[:260] + "...")
    return ok


# Reach on one small program per step, against numbers worked out by hand.
HEAD = "input x : Stream[event, lag 0ms]\ninput y : Stream[event, lag 0ms]\n"
REACH_CASES = [
    ("label l = x", 0, 0),
    ("label l = shift(x, 3s)", 3, -3),
    ("label l = lead(x, 3s)", -3, 3),
    ("label l = rolling(x, 10s, trailing, mean)", 10, 0),
    ("label l = rolling(x, 10s, centred, mean)", 5, 5),
    ("label l = bar(x, 2s, sum)", 2, 0),
    ("label l = bar(x, 2s, sum, at_start)", 0, 2),
    ("label l = rolling(bar(x, 1s, last), 4s, centred, mean)", 3, 2),
    ("label l = lead(bar(x, 1s, last), 5s) / bar(x, 1s, last) - 1", 1, 5),
    ("label l = shift(bar(x, 1s, sum), 2s) + rolling(bar(y, 1s, sum), 7s, trailing, sum)", 8, 0),
    ("label l = asof(bar(x, 1s, count), y)", None, 0),
    ("label l = asof(bar(x, 1s, count), y, forward)", None, None),
    ("label l = ewm(x, 5s, mean)", None, 0),
    ("label l = zscore(x, expanding)", None, 0),
    ("label l = zscore(x, full_sample)", None, None),
    ("label l = fill(bar(x, 2s, last), bar(y, 2s, sum))", 2, 0),
]


def run_reach_tests(quiet=False):
    ok = True
    for body, back, ahead in REACH_CASES:
        r = hitherto.reach(hitherto.compile(HEAD + body + "\n", "case"))["l"]
        want_b = splits.UNBOUNDED if back is None else back * SEC
        want_a = splits.UNBOUNDED if ahead is None else ahead * SEC
        if (r.back, r.ahead) != (want_b, want_a):
            ok = False
            if not quiet:
                print("  %-70s got back %s ahead %s" % (body, splits._text(r.back), splits._text(r.ahead)))
    if not quiet:
        print("  %d reach cases checked" % len(REACH_CASES))
    return ok


# --------------------------------------------------------------- planted bugs

@contextlib.contextmanager
def planted(name):
    real_node = splits._node_reach
    real_keep = splits.PurgedSplit._keep
    real_check = splits.PurgedSplit.check

    def node(fn):
        def wrapped(n, got):
            return fn(n, got, real_node(n, got))
        return wrapped

    if name == "a lead adds nothing ahead":
        def f(n, got, r):
            if n.op == "shift" and dict(n.attrs)["by_ns"] < 0:
                s = got[n.args[0]]
                return (s[0], s[1], s[2], s[3])
            return r
        splits._node_reach = node(f)
    elif name == "a bar adds nothing back":
        def f(n, got, r):
            return (got[n.args[0]][0], r[1], r[2], r[3]) if n.op == "bar" else r
        splits._node_reach = node(f)
    elif name == "a trailing window adds nothing back":
        def f(n, got, r):
            if n.op == "rolling" and dict(n.attrs)["mode"] == "trailing":
                return (got[n.args[0]][0], r[1], r[2], r[3])
            return r
        splits._node_reach = node(f)
    elif name == "a shift adds nothing back":
        def f(n, got, r):
            if n.op == "shift" and dict(n.attrs)["by_ns"] > 0:
                s = got[n.args[0]]
                return (s[0], s[1], s[2], s[3])
            return r
        splits._node_reach = node(f)
    elif name == "asof counted as bounded":
        def f(n, got, r):
            if n.op == "asof":
                c = splits._combine([got[a] for a in n.args])
                return (c[0], r[1], c[2], r[3])
            return r
        splits._node_reach = node(f)
    elif name == "k-fold forgets the lookback after the fold":
        def keep(self, times, a, b):
            before = times + self.ahead < a
            if self.scheme == "walk_forward":
                return before
            return before | (times > b + self.ahead)
        splits.PurgedSplit._keep = keep
    elif name == "check ignores the horizon":
        def check(self, X, train, test):
            saved = self.ahead
            self.ahead = 0
            try:
                return real_check(self, X, train, test)
            finally:
                self.ahead = saved
        splits.PurgedSplit.check = check
    else:
        raise ValueError(name)
    try:
        yield
    finally:
        splits._node_reach = real_node
        splits.PurgedSplit._keep = real_keep
        splits.PurgedSplit.check = real_check


BUGS = [
    ("a lead adds nothing ahead", ("pipeline",)),
    ("a bar adds nothing back", ("panel_finite",)),
    ("a trailing window adds nothing back", ("pipeline",)),
    ("a shift adds nothing back", ("panel_finite",)),
    ("asof counted as bounded", ("panel_asof",)),
    ("k-fold forgets the lookback after the fold", ("pipeline",)),
    ("check ignores the horizon", ()),
]


def main():
    progs = programs()
    print("1-2. changed-test test")
    ok1 = run_changed_tests(progs)
    print("3. check")
    ok3 = run_check_tests(progs)
    print("4. reach")
    ok4 = run_reach_tests()
    if not (ok1 and ok3 and ok4):
        print("FAILED")
        return 1
    print("5. planted bugs")
    missed = 0
    for bug, which in BUGS:
        with planted(bug):
            # Programs are compiled before planting; reach is worked out when a split is made.
            layers = []
            if which and not run_changed_tests(progs, which, quiet=True):
                layers.append("changed-test")
            if not run_check_tests(progs, quiet=True):
                layers.append("check")
            if not run_reach_tests(quiet=True):
                layers.append("reach cases")
            caught = bool(layers)
        print("  %-45s %s" % (bug, ("caught by " + ", ".join(layers)) if caught else "MISSED"))
        missed += not caught
    if missed:
        print("FAILED: %d planted bugs missed" % missed)
        return 1
    print("ALL GOOD")
    return 0


if __name__ == "__main__":
    sys.exit(main())
