#!/usr/bin/env python3
"""Run the compiled pipelines on real days and check the result four ways.

The data is whatever scripts/export_itch.py has put in demo/data/: one
file pair per symbol and day, from NASDAQ TotalView-ITCH. Four programs
are run on each: examples/pipeline.hto, pipeline_carry.hto,
pipeline_fill.hto and pipeline_enough.hto.

1. The export. First on an invented tape built to trip every rule the
   exporter has: the exporter's output must equal a second reading by a
   separate reader that uses only the standard library. Then, when the
   real tapes are at hand, the same comparison on each real day, and the
   exporter run again must reproduce the files in demo/data/.

2. By hand. Each program is also written by hand in pandas
   (scripts/pipeline_by_hand.py), by a different road. The two must
   agree within a small tolerance on every row of the hand-written grid.

3. The reference. The interpreter with no pandas in it
   (scripts/eval_ref.py) is too slow for a whole day, so the day is cut
   into overlapping slices and the interpreter is run on each. Away from
   the edges of a slice its values are what the definitions give for
   the whole day, and the compiled output is compared with them there.
   The slices overlap so that every output row is compared at least once.

4. The promise. At several cut times the data after the cut is changed
   and the program is run again. Every feature row at or before the cut
   must be identical, and so must every label row whose lag had passed
   by then. To show the test can fail, the label is also treated as a
   feature, and its leak must show.

Needs pandas and pyarrow. Usage, from the repo root after `dune build`:
    python3 scripts/diff_itch.py [--quick] [--only NAME] [--tapes DIR] [--data DIR]

`--quick` runs checks 2 to 4 on the first symbol-day only, with a quarter
of the slices and cuts. `--only AAPL_2019-12-30` keeps one symbol-day.
Tapes are looked for in ~/CODE/itch-data/tape unless HITHERTO_ITCH_TAPES or
--tapes says otherwise. Without them the real-day part of check 1 is
skipped and the script says so.
"""

import argparse
import datetime
import functools
import gzip
import math
import os
import random
import struct
import sys
import tempfile
import time
import zoneinfo

HERE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.dirname(HERE)
sys.path.insert(0, HERE)
sys.path.insert(0, os.path.join(ROOT, "runtime"))

try:
    import numpy as np
    import pandas as pd
    import pyarrow  # noqa: F401
except ImportError as missing:
    print("this script needs pandas and pyarrow: %s" % missing)
    sys.exit(2)

import eval_ref  # noqa: E402
import export_itch  # noqa: E402
import itch_inputs  # noqa: E402
import pipeline_by_hand  # noqa: E402

SECOND = 10**9
# Each program with its hand-written twin, and three facts the checks
# below need about it. `look_back` is how far a value can reach back, in
# seconds: through the longest window of one-second returns, plus one
# second that keeps the bar at a slice's edge, which holds a row put
# there by the test, out of every comparison. `spread` is the name the
# program gives to what `momentum` is divided by. `carried` says whether
# a quiet second keeps the last price, which decides whether the label
# has values on a thin stock.
PROGRAMS = [
    ("pipeline.hto", pipeline_by_hand.by_hand, {"look_back": 61, "spread": "vol_60", "carried": False}),
    ("pipeline_carry.hto", pipeline_by_hand.by_hand_carry, {"look_back": 61, "spread": "vol_60", "carried": True}),
    ("pipeline_fill.hto", pipeline_by_hand.by_hand_fill, {"look_back": 61, "spread": "vol_60", "carried": True}),
    ("pipeline_enough.hto", pipeline_by_hand.by_hand_enough, {"look_back": 601, "spread": "vol", "carried": False}),
]
# Forward, a value reaches five seconds, in the label, and one more second
# is kept clear for the same reason as above.
LOOK_AHEAD = 6 * SECOND
LABEL_LAG = 5 * SECOND
# The reference runs on overlapping slices of the day. Each one is a step
# long, plus the reach back and forward, plus two minutes of spare.
STEP = 12 * 60 * SECOND
SPARE = 119 * SECOND
CUTS = 20
# Values are compared as equal within this. Returns are near 1e-5 and the
# features near 1, so the test has to be relative, with a small absolute
# floor for sums that cancel to nearly nothing.
RELATIVE, ABSOLUTE = 1e-9, 1e-12
# pandas keeps running sums for a sliding window and does not recompute
# each one, which leaves an error in the variance of about 1e-23 to 1e-21
# on this data whatever the variance is. When the spread of a window is
# far smaller than its values, that is no longer a small share of it, and
# `momentum`, which divides by the spread, inherits the error. So for
# `momentum` the comparison with the reference allows this much error in
# the variance on top of the usual tolerance. The reference supplies the
# spread, through one extra output added to the program for the purpose.
VARIANCE_NOISE = 1e-19


def close(a, b, relative=RELATIVE):
    if a != a or b != b:
        return a != a and b != b
    if math.isinf(a) or math.isinf(b):
        return a == b
    return abs(a - b) <= ABSOLUTE + relative * max(abs(a), abs(b))


def rows(series):
    """A Series as the reference interpreter wants it: a list of (ns, float)."""
    index = series.index
    if hasattr(index, "as_unit"):
        index = index.as_unit("ns")
    return list(zip((int(t) for t in index.asi8), (float(v) for v in series.to_numpy(dtype="float64"))))


def outputs_of(result):
    """{name: Series} for every output, features first."""
    return dict(result["features"], **result["labels"])


# --- 1. the export ---


def reference_streams(tape_path, symbol):
    """The two streams, derived from the tape without numpy or pandas.

    The rules are the ones in export_itch.py's first comment, written
    again from that description: regular session, trading state T, no
    orphan, over-executed or halted records; the mid from the quote
    before E, C and P records with a bid below an ask, last record at
    each timestamp; the flow from E and C records with a known aggressor
    and not marked non-printable, summed at each timestamp.
    """
    symbols_path = tape_path[: -len(".tape.gz")] + ".symbols.tsv"
    locate = None
    with open(symbols_path, encoding="utf-8") as f:
        for line in f:
            fields = line.split("\t")
            if fields[1] == symbol:
                locate = int(fields[0])
    if locate is None:
        raise ValueError("%s is not in the stock directory" % symbol)
    name = os.path.basename(tape_path)
    day = datetime.datetime(int(name[4:8]), int(name[0:2]), int(name[2:4]),
                            tzinfo=zoneinfo.ZoneInfo("America/New_York"))
    midnight = int(day.timestamp()) * SECOND

    raw = tape_bytes(tape_path)
    low, high = locate & 0xFF, locate >> 8
    mid, flow = {}, {}
    for at in range(0, len(raw), 64):
        if raw[at + 52] != low or raw[at + 53] != high:
            continue
        kind, printable = raw[at + 54 : at + 55], raw[at + 55 : at + 56]
        state, phase, flags = raw[at + 58 : at + 59], raw[at + 59], raw[at + 61]
        if phase != 1 or state != b"T" or flags & (8 | 16 | 32):
            continue
        (stamp,) = struct.unpack_from("<Q", raw, at)
        shares, _, bid, ask = struct.unpack_from("<IIII", raw, at + 28)
        (sign,) = struct.unpack_from("<b", raw, at + 57)
        stamp += midnight
        if kind in (b"E", b"C", b"P") and 0 < bid < ask:
            mid[stamp] = (bid + ask) / 20000.0
        if kind in (b"E", b"C") and sign != 0 and printable != b"N":
            flow[stamp] = flow.get(stamp, 0) + sign * shares
    return sorted(mid.items()), [(t, float(v)) for t, v in sorted(flow.items())]


@functools.lru_cache(maxsize=1)
def tape_bytes(tape_path):
    """The records of a tape as raw bytes, without the file header."""
    with gzip.open(tape_path, "rb") as f:
        f.read(24)
        return f.read()


def differs(name, got, want):
    print("THE EXPORT DIFFERS from the second reading of the tape, stream `%s`" % name)
    print("  exporter : %d rows, first %r" % (len(got), got[:2]))
    print("  reference: %d rows, first %r" % (len(want), want[:2]))
    for g, w in zip(got, want):
        if g != w:
            print("  first difference: exporter %r, reference %r" % (g, w))
            break


def invented_tape(folder, seed=0):
    """A small tape built to trip every rule: records before and after the
    session, halted and flagged ones, one-sided, locked and crossed quotes,
    hidden and non-printable trades, and timestamps that repeat. Returns
    its path. The symbol to export is TEST, with noise from two others."""
    rng = random.Random(seed)
    record = struct.Struct("<QQQIIIIIIIHcccbcBBB2x")
    body, stamp = [], 34_200 * SECOND
    for number in range(1500):
        if rng.random() < 0.6:
            stamp += rng.choice([1, 250, 40_000, 3_000_000, 900_000_000])
        kind = rng.choice([b"E", b"E", b"E", b"C", b"C", b"P", b"Q", b"B"])
        bid = rng.choice([0, 99_900, 100_000, 100_100])
        ask = rng.choice([0, 100_000, 100_100, 100_300]) if rng.random() < 0.3 else bid + 200
        sign = rng.choice([1, -1, 1, -1, 0]) if kind in (b"E", b"C") else 0
        body.append(record.pack(
            stamp, number, number * 3, number, rng.randrange(1, 900), 100_050, bid, ask, 100, 100,
            rng.choice([7, 7, 7, 8, 263]), kind,
            rng.choice([b"Y", b"Y", b"N"]) if kind == b"C" else b"-",
            rng.choice([b"B", b"S"]), sign,
            rng.choice([b"T"] * 12 + [b"H", b"P", b"?"]),
            rng.choice([1] * 10 + [0, 2]), rng.randrange(2),
            rng.choice([0] * 12 + [1, 2, 4, 8, 16, 32]),
        ))
    path = os.path.join(folder, "01022020.tape.gz")
    with gzip.open(path, "wb") as f:
        f.write(struct.pack("<8sIIII", b"ITCHTAPE", 1, 64, 0x01020304, 0))
        f.write(b"".join(body))
    with open(os.path.join(folder, "01022020.symbols.tsv"), "w", encoding="utf-8") as f:
        f.write("locate\tsymbol\tmarket_category\tissue_classification\tetp_flag\n")
        f.write("7\tTEST\tQ\tC\tN\n8\tOTHER\tQ\tC\tN\n263\tFAR\tQ\tC\tN\n")
    return path


def check_export_rules():
    """The exporter against the second reader on the invented tape."""
    with tempfile.TemporaryDirectory() as tmp:
        tape = invented_tape(tmp)
        out = os.path.join(tmp, "out")
        counts, _ = export_itch.export(tape, "TEST", out)
        got = itch_inputs.load("TEST_2020-01-02", out)
        want_mid, want_flow = reference_streams(tape, "TEST")
    for rule in ("outside the regular session", "flagged or not in trading state",
                 "one side of the book empty", "locked or crossed quote", "non-printable executions"):
        if counts[rule] == 0:
            print("the invented tape never trips the rule `%s`" % rule)
            return False
    if counts["mid rows"] == counts["mid records"] or counts["flow rows"] == counts["flow records"]:
        print("the invented tape has no repeated timestamps")
        return False
    for name, fresh, want in (("mid", got[0], want_mid), ("flow", got[1], want_flow)):
        if rows(fresh) != want:
            differs(name + ", invented tape", rows(fresh), want)
            return False
    return True


def check_export(tape_path, dataset, data_dir, mid, flow):
    """One real day's export against the second reader. Returns (ok, checked)."""
    if not os.path.exists(tape_path):
        return True, False
    with tempfile.TemporaryDirectory() as tmp:
        export_itch.export(tape_path, dataset["symbol"], tmp)
        again = itch_inputs.load(dataset["name"], tmp)
    want_mid, want_flow = reference_streams(tape_path, dataset["symbol"])
    for name, stored, fresh, want in (("mid", mid, again[0], want_mid), ("flow", flow, again[1], want_flow)):
        if rows(fresh) != want:
            differs(name, rows(fresh), want)
            return False, True
        if rows(stored) != want:
            print("demo/data holds a different `%s` for %s from the one the exporter writes now"
                  % (name, dataset["name"]))
            print("  run scripts/export_itch.py again")
            return False, True
    return True, True


def check_duplicates_refused(run, mid, flow):
    """A real feed repeats timestamps. The runtime must refuse them, not guess."""
    doubled = pd.concat([mid.iloc[:5], mid.iloc[4:]])
    try:
        run(doubled, flow)
    except ValueError:
        return True
    print("the runtime accepted an input with a repeated timestamp")
    return False


# --- 2. by hand ---


def check_by_hand(name, got, hand):
    """Returns (ok, rows compared, largest difference, edge rows, edge rows with a value)."""
    compared, worst, edge, edge_valued = 0, 0.0, 0, 0
    for output in got:
        a, b = got[output], hand[output]
        extra = b.index.difference(a.index)
        if len(extra):
            print("%s: `%s` by hand has %d rows the compiled output lacks" % (name, output, len(extra)))
            return False, 0, 0.0, 0, 0
        outside = a.index.difference(b.index)
        edge += len(outside)
        edge_valued += int(a[outside].notna().sum())
        x = a[b.index].to_numpy(dtype="float64")
        y = b.to_numpy(dtype="float64")
        for i in range(len(x)):
            if not close(x[i], y[i]):
                print("%s: `%s` DIFFERS from the hand-written version at %s" % (name, output, b.index[i]))
                print("  compiled: %r   by hand: %r" % (x[i], y[i]))
                return False, 0, 0.0, 0, 0
        both = ~np.isnan(x) & ~np.isnan(y) & ~np.isinf(x)
        if both.any():
            worst = max(worst, float(np.abs(x[both] - y[both]).max()))
        compared += len(x)
    return True, compared, worst, edge, edge_valued


# --- 3. the reference, slice by slice ---


def bar_end(stamp):
    return -(-stamp // SECOND) * SECOND


def slice_of(stream, a, b):
    """The rows of one input with a < t <= b, plus up to two rows the test
    adds so that the slice behaves, away from its edges, like the whole day.

    The whole day has a bar for every second between its first row and its
    last, and a carried price at each of them. A slice on its own would
    start its bars at its own first row and know nothing of the price
    before. So when the day has rows at or before `a`, a row is put at `a`
    holding the last value known by then, and when it has rows after `b`,
    one is put at `b` in the same way. Both come from the data and not
    from the compiled output. The bars they sit in are wrong, and the
    comparison stays more than a window's reach away from them.
    """
    inside = [(t, v) for t, v in stream if a < t <= b]
    first, last = stream[0][0], stream[-1][0]
    if first <= a < last:
        inside.insert(0, (a, [v for t, v in stream if t <= a][-1]))
    if first <= b < last and inside[-1][0] != b:
        inside.append((b, inside[-1][1]))
    return inside


def check_slices(name, src, got, inputs, quick, facts):
    """Returns (ok, slices run, rows compared, rows that needed the wider
    tolerance, whether every output row was covered)."""
    divides_by = {"momentum": facts["spread"]}
    look_back = facts["look_back"] * SECOND
    probes = "".join("label %s_probe = %s\n" % (spread, spread) for spread in set(divides_by.values()))
    decls = eval_ref.parse(src + "\n" + probes)
    streams = {key: rows(series) for key, series in inputs.items()}
    # Slices begin and end on whole seconds, so no bar is cut in two.
    start = bar_end(min(s[0][0] for s in streams.values())) - 2 * 60 * SECOND
    end = bar_end(max(s[-1][0] for s in streams.values())) + 60 * SECOND
    full = {output: dict(rows(series)) for output, series in got.items()}
    uncovered = {output: set(table) for output, table in full.items()}

    slices, compared, widened, a, number = 0, 0, 0, start, 0
    while a < end:
        b = a + STEP + look_back + SPARE
        number += 1
        if quick and number % 4 != 1:
            a += STEP
            continue
        part = {key: slice_of(stream, a, b) for key, stream in streams.items()}
        earlier = any(s[0][0] <= a for s in streams.values())
        later = any(s[-1][0] > b for s in streams.values())
        low = a + look_back if earlier else -math.inf
        high = b - LOOK_AHEAD if later else math.inf
        want_groups = eval_ref.run(decls, part)
        want = dict(want_groups["features"], **want_groups["labels"])
        for output, table in full.items():
            ref = {t: v for t, v in want[output] if low <= t <= high}
            mine = {t: v for t, v in table.items() if low <= t <= high}
            spread = dict(want[divides_by[output] + "_probe"]) if output in divides_by else {}
            for t in sorted(set(ref) | set(mine)):
                x, y = mine.get(t, math.nan), ref.get(t, math.nan)
                if close(x, y):
                    continue
                divisor = spread.get(t, math.nan)
                if divisor > 0 and close(x, y, RELATIVE + VARIANCE_NOISE / (divisor * divisor)):
                    widened += 1
                    continue
                print("%s: `%s` DIFFERS from the reference at %s" % (name, output, pd.Timestamp(t, tz="UTC")))
                print("  compiled: %r   reference: %r" % (x, y))
                return False, 0, 0, 0, False
            compared += len(set(ref) | set(mine))
            uncovered[output] -= set(mine)
        slices += 1
        a += STEP
    return True, slices, compared, widened, not any(uncovered.values())


# --- 4. the promise ---


def changed_after(rng, series, cut):
    """The same rows up to the cut. After it: other values, and some rows
    gone, with the last row kept so the stream ends where it did."""
    stamps = series.index.asi8
    later = np.flatnonzero(stamps > cut)
    if not len(later):
        return series
    values = series.to_numpy(dtype="float64").copy()
    values[later] = values[later] * rng.uniform(0.5, 1.5, len(later)) + rng.uniform(-1, 1, len(later))
    keep = np.ones(len(series), dtype=bool)
    keep[later[:-1]] = rng.random(len(later) - 1) > 0.3
    return pd.Series(values[keep], index=series.index[keep])


def same(a, b):
    return a.index.equals(b.index) and np.array_equal(
        a.to_numpy(dtype="float64"), b.to_numpy(dtype="float64"), equal_nan=True
    )


def cut_times(rng, mid, cuts):
    """Half the cuts fall anywhere in the day. The other half fall one
    nanosecond before a real row, which is where a cut is hardest to
    survive: the very next thing to happen is the first thing changed."""
    stamps = mid.index.asi8
    first, last = int(stamps[0]) + 120 * SECOND, int(stamps[-1]) - 120 * SECOND
    inside = stamps[(stamps > first) & (stamps < last)]
    chosen = []
    for number in range(cuts):
        if number % 2 and len(inside):
            chosen.append(int(inside[rng.integers(len(inside))]) - 1)
        else:
            chosen.append(int(rng.integers(first, last)))
    return chosen


def check_promise(name, run, got_groups, mid, flow, cuts, seed=0):
    """Returns (ok, cuts tried, rows that stayed identical, cuts where a
    later output changed, cuts where the label's leak showed)."""
    rng = np.random.default_rng(seed)
    identical = moved = shown = 0
    for cut in cut_times(rng, mid, cuts):
        again = run(changed_after(rng, mid, cut), changed_after(rng, flow, cut))
        cut_time = pd.Timestamp(cut, tz="UTC")
        changed_later = False
        for group, lag in (("features", 0), ("labels", LABEL_LAG)):
            for output, before in got_groups[group].items():
                after = again[group][output]
                known = cut_time - pd.Timedelta(lag)
                a, b = before[before.index <= known], after[after.index <= known]
                if not same(a, b):
                    print("%s: THE FUTURE LEAKED into `%s` with the data changed after %s"
                          % (name, output, cut_time))
                    differs_at = a.index.symmetric_difference(b.index)
                    if not len(differs_at):
                        x, y = a.to_numpy(), b.to_numpy()
                        where = np.flatnonzero(~((x == y) | (np.isnan(x) & np.isnan(y))))
                        print("  first row that differs: %s, %r against %r"
                              % (a.index[where[0]], x[where[0]], y[where[0]]))
                    else:
                        print("  rows exist in one run and not the other, the first at %s" % differs_at[0])
                    return False, 0, 0, 0, 0
                identical += len(a)
                if not same(before, after):
                    changed_later = True
        moved += changed_later
        # Testing the test: a label is late by design. Read as a feature, it must show.
        for output, before in got_groups["labels"].items():
            after = again["labels"][output]
            if not same(before[before.index <= cut_time], after[after.index <= cut_time]):
                shown += 1
                break
    return True, cuts, identical, moved, shown


def timed(run, mid, flow, repeats=5):
    best = math.inf
    for _ in range(repeats):
        began = time.perf_counter()
        run(mid, flow)
        best = min(best, time.perf_counter() - began)
    return best


def check_programs(label, mid, flow, quick):
    """Checks 2 to 4 for each program on one symbol-day."""
    for file_name, by_hand, facts in PROGRAMS:
        with open(os.path.join(ROOT, "examples", file_name), encoding="utf-8") as f:
            src = f.read()
        name = "%s, %s" % (label, file_name)
        run = itch_inputs.load_run(itch_inputs.compile_pipeline(file_name))
        if not check_duplicates_refused(run, mid, flow):
            return False
        got_groups = run(mid, flow)
        got = outputs_of(got_groups)
        hand_groups = by_hand(mid, flow)
        names = {group: list(got_groups[group]) for group in ("features", "labels")}
        hand_names = {group: list(hand_groups[group]) for group in ("features", "labels")}
        if names != hand_names:
            print("%s: the compiled program returns %r, and by hand it is %r" % (name, names, hand_names))
            return False

        ok, hand_rows, worst, edge, edge_valued = check_by_hand(name, got, outputs_of(hand_groups))
        if not ok:
            return False
        ok, slices, ref_rows, widened, covered = check_slices(
            name, src, got, {"mid": mid, "flow": flow}, quick, facts
        )
        if not ok:
            return False
        if not covered and not quick:
            print("%s: the slices did not cover every output row" % name)
            return False
        ok, cuts, identical, moved, shown = check_promise(
            name, run, got_groups, mid, flow, CUTS // 4 if quick else CUTS
        )
        if not ok:
            return False
        # Without a carried price, the label on a thin stock is missing nearly
        # everywhere, so it can fail to show for want of anything to show. The
        # carried programs have a label on nearly every row and no such excuse.
        if moved == 0 or (shown == 0 and facts["carried"]):
            print("%s: changing the future changed nothing, so the leak test is not working" % name)
            return False
        present = {output: int(series.notna().sum()) for output, series in got.items()}
        print(
            "%s: outputs have %s rows with a value; by hand agrees on %d rows (largest difference %.3g, "
            "%d edge rows outside the hand-written grid, %d of them with a value); the reference agrees "
            "on %d rows in %d slices%s, %d of them only within the wider tolerance for a tiny spread; "
            "with the future changed at %d cuts, %d rows known by the cut "
            "stayed identical, later rows changed at %d cuts, and the label read as a feature showed "
            "its leak at %d; one run takes %.0f ms"
            % (name, ", ".join("%s %d of %d" % (k, v, len(got[k])) for k, v in present.items()),
               hand_rows, worst, edge, edge_valued, ref_rows, slices,
               ", covering every output row" if covered else " (not every row: --quick)", widened,
               cuts, identical, moved, shown, 1000 * timed(run, mid, flow))
        )
    return True


def main():
    parser = argparse.ArgumentParser(description="Check the compiled pipelines on real days.")
    parser.add_argument("--quick", action="store_true")
    parser.add_argument("--only", help="one symbol-day, by its file stem, such as AAPL_2019-12-30")
    parser.add_argument("--tapes", default=export_itch.TAPES)
    parser.add_argument("--data", default=itch_inputs.DATA)
    parser.add_argument("--require-tape", action="store_true",
                        help="fail, instead of skipping, when a real tape is missing")
    args = parser.parse_args()

    datasets = itch_inputs.datasets(args.data)
    if args.only:
        datasets = [d for d in datasets if d["name"] == args.only]
    if not datasets:
        print(itch_inputs.HOW_TO_EXPORT)
        return 2

    if not check_export_rules():
        return 1
    print("the exporter equals a second reading on an invented tape that trips every one of its rules")

    for number, dataset in enumerate(datasets):
        mid, flow = itch_inputs.load(dataset["name"], args.data)
        tape_path = os.path.join(args.tapes, dataset["tape"])
        if args.require_tape and not os.path.exists(tape_path):
            print("the tape is not at %s" % tape_path)
            return 2
        ok, checked = check_export(tape_path, dataset, args.data, mid, flow)
        if not ok:
            return 1
        label = "%s on %s" % (dataset["symbol"], dataset["date"])
        print("%s: %d mid rows and %d flow rows; %s"
              % (label, len(mid), len(flow),
                 "the export equals a second reading of the tape" if checked
                 else "the export was NOT re-derived, because the tape is not in %s" % args.tapes))
        if args.quick and number > 0:
            continue
        if not check_programs(label, mid, flow, args.quick):
            return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
