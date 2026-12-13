#!/usr/bin/env python3
"""Late rows in live mode, in the Python streaming backend.

With `set_lateness(L)` a live engine takes a row up to L nanoseconds earlier
than the latest row seen so far. It holds such rows and lets them in, in time
order, once the latest row is L past them, so the operators still see rows in
time order. A row later than that is refused.

The check replays the four programs of scripts/check_cpp_live.py (the many
stocks seeds, market_beta, live_ops and extra_ops) with each row delayed by a
random amount up to L before it arrives, for two values of L, and requires:

  1. the same output as pandas, symbol by symbol and row by row;
  2. the same rows, bit for bit, as the run in time order, each one emitted on
     the push this file's own model of the buffer says lets in the row that
     produced it (the model is written here, apart from the runtime);
  3. a row later than L is refused with the engine left as it was, so the
     rest of the run gives the same output as a run without that row;
  4. `set_lateness` after the first push, or with a negative value, is
     refused; outside live mode rows go straight in; `advance` and `flush`
     let held rows in first.

Rows with equal times get equal delays, so they arrive in the order they
had: which of two rows at one moment counts as the later one is the feed's
business, and the buffer keeps the order it is given.

scripts/check_cpp_live.py, scripts/check_rust_live.py and
scripts/check_ocaml_live.py replay the same late orders through the other
live engines and require the push for every row to match this one.
"""

import heapq
import os
import random
import sys

import numpy as np
import pandas as pd

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT)
sys.path.insert(0, os.path.join(ROOT, "runtime"))
sys.path.insert(0, os.path.join(ROOT, "scripts"))

import hitherto  # noqa: E402
import check_cpp_live as ccl  # noqa: E402
from check_ocaml_panels import MANY, MANY_FEATURES, check_against, ordered_many  # noqa: E402

SEC = 1_000_000_000
# A quarter of a second holds back a few rows; two seconds holds rows across
# the 1 s bar edges that every program here has.
LATENESSES = (250_000_000, 2 * SEC)


def late_order(rows, lateness, seed):
    """`rows` (in time order) as they arrive when each is delayed by up to
    `lateness`. Rows sharing a time share a delay, so keep their order."""
    rng = random.Random(seed * 1_000_003 + lateness)
    delay = {}
    keyed = []
    for k, r in enumerate(rows):
        t = r[0]
        if t not in delay:
            delay[t] = rng.randint(0, lateness)
        keyed.append((t + delay[t], k, r))
    keyed.sort(key=lambda x: (x[0], x[1]))
    return [r for _, _, r in keyed]


def late_order_np(rows, lateness, seed):
    """late_order for a long list, with numpy's generator: the real day."""
    ts = np.fromiter((r[0] for r in rows), dtype=np.int64, count=len(rows))
    uniq, inv = np.unique(ts, return_inverse=True)
    delay = np.random.default_rng(seed).integers(0, lateness, size=len(uniq), endpoint=True)
    perm = np.argsort(ts + delay[inv], kind="stable")
    return [rows[i] for i in perm.tolist()]


def release_schedule(arrivals, lateness):
    """The model of the buffer. Returns the rows in the order they go into the
    operators and, for each, the push that lets it in (-1: the flush)."""
    heap, order, at = [], [], []
    late_max = None
    for k, r in enumerate(arrivals):
        t = r[0]
        assert late_max is None or t >= late_max - lateness, "the late order breaks its own lateness"
        heapq.heappush(heap, (t, k, r))
        late_max = t if late_max is None else max(late_max, t)
        while heap and heap[0][0] <= late_max - lateness:
            order.append(heapq.heappop(heap)[2])
            at.append(k)
    while heap:
        order.append(heapq.heappop(heap)[2])
        at.append(-1)
    return order, at


def inversions(arrivals):
    """How many rows arrive after a row stamped later than themselves."""
    n, top = 0, None
    for r in arrivals:
        if top is not None and r[0] < top:
            n += 1
        top = r[0] if top is None else max(top, r[0])
    return n


def remap(timed, at):
    return {
        name: {sym: [(t, v, (at[i] if i >= 0 else -1)) for t, v, i in rows] for sym, rows in by_sym.items()}
        for name, by_sym in timed.items()
    }


def same_bits(a, b):
    if len(a) != len(b):
        return False
    for (ta, va, ia), (tb, vb, ib) in zip(a, b):
        if ta != tb or ia != ib:
            return False
        if va != va or vb != vb:
            if not (va != va and vb != vb):
                return False
        elif np.float64(va).view(np.uint64) != np.float64(vb).view(np.uint64):
            return False
    return True


def compare_exact(label, got, want, features):
    problems = []
    for name in features:
        for sym in sorted(set(got[name]) | set(want[name])):
            if not same_bits(got[name].get(sym, []), want[name].get(sym, [])):
                problems.append("%s %s[%s]" % (label, name, sym))
    return problems


def programs():
    """(label, file tag, seed, rows in time order, Python replay, pandas output, features)."""
    out = []
    for seed in ccl.ALL_SEEDS:
        mid, flow, index = ccl.live_panel(seed)
        exp = hitherto.compile_file(MANY, backend="pandas").run(mid=mid, flow=flow, index=index)["features"]
        out.append(("many seed %d" % seed, "many_s%d" % seed, seed, ordered_many(mid, flow, index), ccl.python_live_many, exp, MANY_FEATURES))
    bmid, bindex = ccl.invented_beta_panel()
    exp = hitherto.compile_file(ccl.BETA, backend="pandas").run(mid=bmid, index=bindex)["features"]
    out.append(("market_beta", "beta", 21, ccl.ordered_beta(bmid, bindex), ccl.python_live_beta, exp, ccl.BETA_FEATURES))
    lmid, lflow, lindex = live_ops_inputs()
    raw = hitherto.compile(ccl.LIVE_OPS_SRC, name="live_ops.hto", backend="pandas").run(
        mid=lmid, flow=lflow, index=lindex)["features"]
    exp = {f: ({"": raw[f]} if f in ccl.LIVE_OPS_STREAM_FEATURES else raw[f]) for f in ccl.LIVE_OPS_FEATURES}
    out.append(("live_ops", "live_ops", 22, ordered_many(lmid, lflow, lindex), ccl.python_live_ops, exp, ccl.LIVE_OPS_FEATURES))
    emid, eflow, eindex, euniv = extra_ops_inputs()
    raw = hitherto.compile(ccl.EXTRA_OPS_SRC, name="extra_ops.hto", backend="pandas").run(
        mid=emid, flow=eflow, index=eindex, univ=euniv)["features"]
    exp = {f: ({"": raw[f]} if f in ccl.EXTRA_OPS_STREAM_FEATURES else raw[f]) for f in ccl.EXTRA_OPS_FEATURES}
    out.append(("extra_ops", "extra_ops", 23, ccl.ordered_extra(emid, eflow, eindex, euniv), ccl.python_live_extra, exp,
                ccl.EXTRA_OPS_FEATURES))
    return out


def live_ops_inputs():
    return ccl.live_ops_inputs()


def extra_ops_inputs():
    return ccl.extra_ops_inputs()


def check_refusal(lateness):
    """A row later than the lateness is refused and changes nothing."""
    mid, flow, index = ccl.live_panel(7)
    rows = ordered_many(mid, flow, index)
    arrivals = late_order(rows, lateness, 7)
    cut = len(arrivals) // 2
    late_max = max(r[0] for r in arrivals[:cut])
    eng = hitherto.compile_file(MANY, backend="stream").stream()
    eng.live = True
    eng.set_lateness(lateness)
    got = {name: {} for name in MANY_FEATURES}

    def push(r):
        t, _, code, sym, v = r
        if code == 0:
            eng.push_panel("mid", sym, t, v)
        elif code == 1:
            eng.push_panel("flow", sym, t, v)
        else:
            eng.push("index", t, v)

    def drain():
        for name, by_sym in eng.drain().items():
            for s, rr in by_sym.items():
                got[name].setdefault(s, []).extend(rr)

    for i, r in enumerate(arrivals):
        if i == cut:
            for bad in ((late_max - lateness - 1, 0, 0, "AAPL", 1.0), (late_max - lateness - 1, 0, 2, "", 1.0)):
                try:
                    push(bad)
                except ValueError as e:
                    assert "at most %d ns late" % lateness in str(e), str(e)
                else:
                    raise AssertionError("a row %d ns too late was taken" % 1)
                drain()
        push(r)
        drain()
    eng.flush()
    drain()
    want = hitherto.compile_file(MANY, backend="pandas").run(mid=mid, flow=flow, index=index)["features"]
    problems, _ = check_against("refusal", got, want, MANY_FEATURES)
    assert not problems, problems[:5]


def check_api():
    eng = hitherto.compile_file(MANY, backend="stream").stream()
    for bad in (-1,):
        try:
            eng.set_lateness(bad)
        except ValueError:
            pass
        else:
            raise AssertionError("a negative lateness was taken")
    eng.set_lateness(pd.Timedelta("1s"))
    assert eng.lateness == SEC
    eng.push_panel("mid", "AAPL", 5 * SEC, 100.0)
    try:
        eng.set_lateness(0)
    except RuntimeError:
        pass
    else:
        raise AssertionError("the lateness changed after a push")
    # Outside live mode nothing is held, and order across symbols is not looked at.
    eng.push_panel("mid", "MSFT", 1 * SEC, 100.0)
    assert not eng._held

    # In live mode `advance` lets in held rows up to its watermark, then
    # closes what that settles; `flush` lets in the rest.
    mid, flow, index = ccl.live_panel(8)
    rows = ordered_many(mid, flow, index)
    want = hitherto.compile_file(MANY, backend="pandas").run(mid=mid, flow=flow, index=index)["features"]
    eng = hitherto.compile_file(MANY, backend="stream").stream()
    eng.live = True
    eng.set_lateness(10 * SEC)
    for t, _, code, sym, v in late_order(rows, 10 * SEC, 8):
        if code == 0:
            eng.push_panel("mid", sym, t, v)
        elif code == 1:
            eng.push_panel("flow", sym, t, v)
        else:
            eng.push("index", t, v)
    held_before = len(eng._held)
    wm = eng._late_max - 5 * SEC
    eng.advance(wm)
    assert held_before > 0 and all(h[0] > wm for h in eng._held), "advance left a held row at or before its watermark"
    # A row before one that went in is refused, though within the lateness.
    try:
        eng.push_panel("mid", "AAPL", eng._clock - 1, 1.0)
    except ValueError as e:
        assert "are closed" in str(e), str(e)
    else:
        raise AssertionError("a row before one that went in was taken after advance")
    eng.flush()
    assert not eng._held
    got = {name: {} for name in MANY_FEATURES}
    for name, by_sym in eng.drain().items():
        for s, rr in by_sym.items():
            got[name].setdefault(s, []).extend(rr)
    problems, _ = check_against("advance+flush", got, want, MANY_FEATURES)
    assert not problems, problems[:5]


def main():
    total_rows = 0
    progs = programs()
    for label, _, seed, rows, replay, expected, features in progs:
        base = replay(rows)
        for lateness in LATENESSES:
            arrivals = late_order(rows, lateness, seed)
            order, at = release_schedule(arrivals, lateness)
            assert order == rows, "%s: the buffer model does not put rows back in time order" % label
            late = replay(arrivals, lateness)
            problems, n_rows = check_against("pandas " + label, ccl.strip_idx(late), expected, features)
            assert not problems, "%s, lateness %d: %s" % (label, lateness, problems[:5])
            problems = compare_exact(label, late, remap(base, at), features)
            assert not problems, "%s, lateness %d: rows differ from the in-order run moved to the model's push: %s" % (
                label, lateness, problems[:5])
            total_rows += n_rows
            print("  %-13s lateness %4d ms: %5d of %5d rows arrive out of order; %s rows match pandas and the "
                  "in-order run, each on the model's push"
                  % (label, lateness // 1_000_000, inversions(arrivals), len(arrivals), format(n_rows, ",")))
    for lateness in LATENESSES:
        check_refusal(lateness)
    print("  a row 1 ns later than the lateness is refused and changes nothing (both lateness values)")
    check_api()
    print("  set_lateness is refused after a push and when negative; advance and flush let held rows in, "
          "and a row before one let in is refused")
    print("late rows verified in the Python streaming backend: %s rows over %d programs and %d lateness values"
          % (format(total_rows, ","), len(progs), len(LATENESSES)))
    return 0


if __name__ == "__main__":
    sys.exit(main())
