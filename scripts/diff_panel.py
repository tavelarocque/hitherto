#!/usr/bin/env python3
"""The many-stocks program on real data: examples/many_stocks.hto on the
stocks that scripts/export_panel.py wrote, checked five ways.

1. The export. The exporter is run again, into a scratch folder, and
   must write what is in demo/data/panels, so the files being tested are
   the ones this exporter makes. The stocks in the panel are chosen
   again from a second count of the tape, made without numpy, and must
   be the same stocks. For a few of them and for the index, every
   exported row is compared with a second reading of the tape, the one
   scripts/diff_itch.py has.

2. By hand. The compiled program is run on the whole day, every stock.
   scripts/many_by_hand.py computes the same outputs on one table with a
   column for each stock. Every output must have the same rows for every
   stock and the same value in each.

3. The reference. On short stretches of the day and a handful of
   stocks, the compiled program and the reference interpreter in
   scripts/eval_ref.py are run on the same rows, and must agree on every
   row. The reference is far too slow for the whole day. For these runs
   `top(trades, 100)` is rewritten to a `top` of fewer, since a hundred
   out of eight would choose everybody.

4. The promise. A cut time is picked. A second day is made that keeps
   every row up to the cut and differs after it: prices and trades
   changed, rows gone, stocks that stop trading at the cut, and stocks
   whose first trade came after the cut removed altogether. The moment
   the day ends is kept. Every feature row at or before the cut must be
   identical in the two runs, and must exist in both. The label is read
   as a feature too, and must show its leak.

5. How long the compiled program takes on the whole day. One machine,
   one day: a figure to know, not a benchmark.

Needs the exported panel, pandas, numpy and pyarrow, and for check 1 the
tape. Usage, from the repo root after `dune build`:
    python3 scripts/export_panel.py        # once
    python3 scripts/diff_panel.py
    python3 scripts/diff_panel.py --quick  # fewer cuts, stretches and second readings

Exit code 0 when everything agrees, 1 when something differs, and 2
when the panel has not been exported. With --require-tape a missing
tape is a failure and not a check left out.
"""

import gc
import os
import sys
import time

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

import diff_itch  # noqa: E402
import eval_ref  # noqa: E402
import export_itch  # noqa: E402
import export_panel  # noqa: E402
import itch_inputs  # noqa: E402
import many_by_hand  # noqa: E402

PROGRAM = "many_stocks.hto"
SECOND = 10**9
LABEL_LAG = 5 * SECOND
RELATIVE, ABSOLUTE = diff_itch.RELATIVE, diff_itch.ABSOLUTE
STRETCH = 240 * SECOND  # how much of the day each run of the reference sees
FEWER = 3  # the `top` used with the reference, in place of 100


def outputs(result):
    """{name: {symbol: Series}} for every output of a run, features first."""
    return dict(result["features"], **result["labels"])


def near(x, y):
    """Element by element: equal within the usual tolerance, with missing
    equal to missing and an infinite value equal only to itself."""
    both_missing = np.isnan(x) & np.isnan(y)
    infinite = np.isinf(x) | np.isinf(y)
    with np.errstate(invalid="ignore"):
        close = np.abs(x - y) <= ABSOLUTE + RELATIVE * np.maximum(np.abs(x), np.abs(y))
    return both_missing | np.where(infinite, x == y, close)


def same_panels(what, got, want, exact=False):
    """Compare two panels row for row. A stock with no rows and a stock
    that is not there are the same. Returns (ok, rows compared, largest
    difference)."""
    rows, worst = 0, 0.0
    for symbol in sorted(set(got) | set(want)):
        a = got.get(symbol)
        b = want.get(symbol)
        a_rows = 0 if a is None else len(a)
        b_rows = 0 if b is None else len(b)
        if a_rows == 0 and b_rows == 0:
            continue
        if a_rows == 0 or b_rows == 0 or not a.index.equals(b.index):
            print("%s: stock %s has %d rows on one side and %d on the other, or at different times"
                  % (what, symbol, a_rows, b_rows))
            if a_rows and b_rows:
                odd = a.index.symmetric_difference(b.index)
                print("  the first row only one side has is at %s" % odd[0])
            return False, 0, 0.0
        x, y = a.to_numpy(dtype="float64"), b.to_numpy(dtype="float64")
        agree = ((x == y) | (np.isnan(x) & np.isnan(y))) if exact else near(x, y)
        if not agree.all():
            at = int(np.flatnonzero(~agree)[0])
            print("%s: stock %s DIFFERS at %s: %r against %r" % (what, symbol, a.index[at], x[at], y[at]))
            return False, 0, 0.0
        finite = np.isfinite(x) & np.isfinite(y)
        if finite.any():
            worst = max(worst, float(np.abs(x[finite] - y[finite]).max()))
        rows += len(x)
    return True, rows, worst


# --- 1. the export ---


def second_count(tape_path):
    """{locate: executions that count towards flow}, from the raw bytes of
    the tape, with the conditions written out once more."""
    raw = diff_itch.tape_bytes(tape_path)
    counts = {}
    for at in range(0, len(raw), 64):
        if raw[at + 59] != 1 or raw[at + 58 : at + 59] != b"T" or raw[at + 61] & (8 | 16 | 32):
            continue
        if raw[at + 54 : at + 55] not in (b"E", b"C") or raw[at + 57] == 0 or raw[at + 55 : at + 56] == b"N":
            continue
        locate = raw[at + 52] | (raw[at + 53] << 8)
        counts[locate] = counts.get(locate, 0) + 1
    return counts


def check_choice(tape_path, description):
    """The stocks in the panel are the ones the rule picks from a second count."""
    symbols_path = tape_path[: -len(".tape.gz")] + ".symbols.tsv"
    listed = {}
    with open(symbols_path, encoding="utf-8") as f:
        for number, line in enumerate(f):
            fields = line.rstrip("\n").split("\t")
            if number and fields[2] in ("Q", "G", "S") and fields[3] == "C" and fields[4] == "N":
                listed[int(fields[0])] = fields[1]
    counts = second_count(tape_path)
    ranked = sorted((counts[locate], symbol) for locate, symbol in listed.items() if counts.get(locate, 0) > 0)
    n, wanted = len(ranked), len(description["stocks"])
    places = sorted({int(k * (n - 1) / (wanted - 1) + 0.5) for k in range(wanted)}) if wanted > 1 else [(n - 1) // 2]
    want = [(place, ranked[place][1], ranked[place][0]) for place in places]
    got = [(s["place"], s["symbol"], s["executions"]) for s in description["stocks"]]
    if n != description["candidates"] or got != want:
        print("THE CHOICE OF STOCKS DIFFERS from a second count of the tape")
        print("  candidates: exporter %d, second count %d" % (description["candidates"], n))
        for g, w in zip(got, want):
            if g != w:
                print("  first difference: exporter %r, second count %r" % (g, w))
                break
        return False
    return True


def check_rows(tape_path, mid, flow, index, description, how_many):
    """Every exported row of a few stocks, and of the index, against a
    second reading of the tape."""
    stocks = description["stocks"]
    step = max(1, (len(stocks) - 1) // max(1, how_many - 1))
    picked = [stocks[i]["symbol"] for i in range(len(stocks) - 1, -1, -step)][:how_many]
    for symbol in picked:
        want_mid, want_flow = diff_itch.reference_streams(tape_path, symbol)
        for name, panel, want in (("mid", mid, want_mid), ("flow", flow, want_flow)):
            got = diff_itch.rows(panel[symbol]) if symbol in panel else []
            if got != want:
                diff_itch.differs("%s of %s" % (name, symbol), got, want)
                return False, picked
    want_index, _ = diff_itch.reference_streams(tape_path, description["index"]["symbol"])
    if diff_itch.rows(index) != want_index:
        diff_itch.differs("index", diff_itch.rows(index), want_index)
        return False, picked
    return True, picked


def check_fresh(tape_path, mid, flow, index, description):
    """A fresh run of the exporter writes the panel that is on disk."""
    import tempfile

    with tempfile.TemporaryDirectory() as scratch:
        fresh, _ = export_panel.export(
            tape_path, len(description["stocks"]), description["index"]["symbol"], scratch
        )
        again = itch_inputs.load_panel(description["date"], scratch)
    if fresh["stocks"] != description["stocks"] or fresh["candidates"] != description["candidates"]:
        print("THE EXPORTER NOW CHOOSES DIFFERENT STOCKS from the ones in demo/data/panels")
        for a, b in zip(fresh["stocks"], description["stocks"]):
            if a != b:
                print("  first difference: now %r, on disk %r" % (a, b))
                break
        return False
    for name, got, want in (("mid", again[0], mid), ("flow", again[1], flow), ("index", {"": again[2]}, {"": index})):
        ok, _, _ = same_panels("THE EXPORTER NOW WRITES A DIFFERENT `%s`" % name, got, want, exact=True)
        if not ok:
            return False
    return True


def check_rule():
    """The rule for choosing, on numbers small enough to check by eye."""
    candidates = [(c, "S%02d" % c, c) for c in range(1, 12)]  # eleven stocks with 1 to 11 executions
    problems = []
    if [row[1] for row in export_panel.choose(candidates, 3)] != [1, 6, 11]:
        problems.append("3 of 11 should be the first, the middle and the last")
    if [row[1] for row in export_panel.choose(candidates, 6)] != [1, 3, 5, 7, 9, 11]:
        problems.append("6 of 11 should be every second one")
    if len(export_panel.choose(candidates, 50)) != 11:
        problems.append("asking for more than there are should give them all")
    tied = [(5, "B", 2), (5, "A", 1), (1, "C", 3)]
    if [row[2] for row in export_panel.choose(tied, 3)] != ["C", "A", "B"]:
        problems.append("stocks with the same count should go in order of symbol")
    for problem in problems:
        print("the rule for choosing stocks: " + problem)
    return not problems


# --- 3. the reference ---


def as_rows(series):
    return diff_itch.rows(series)


def stretch_of(series, a, b):
    """The rows of one series with a < t <= b."""
    stamps = series.index.asi8
    return series[(stamps > a) & (stamps <= b)]


def check_reference(code_fewer, decls, mid, flow, index, description, quick):
    """The compiled program and the reference on the same short stretches
    of real rows. Returns (ok, stretches, rows compared)."""
    namespace = {}
    exec(compile(code_fewer, "generated.py", "exec"), namespace)
    stocks = description["stocks"]
    # Eight stocks, from the most traded down to a thin one.
    symbols = [stocks[i]["symbol"] for i in range(len(stocks) - 1, 40, -20)]
    day_start, day_end = index.index.asi8[0], index.index.asi8[-1]
    starts = [0.08, 0.5, 0.93] if quick else [0.02, 0.08, 0.2, 0.35, 0.5, 0.65, 0.8, 0.93, 0.985]
    compared = 0
    for share in starts:
        a = int(day_start + share * (day_end - day_start))
        b = a + STRETCH
        part = {
            "mid": {k: stretch_of(mid[k], a, b) for k in symbols if k in mid},
            "flow": {k: stretch_of(flow[k], a, b) for k in symbols if k in flow},
            "index": stretch_of(index, a, b),
        }
        got = outputs(namespace["run"](part["mid"], part["flow"], part["index"]))
        want_groups = eval_ref.run(decls, {
            "mid": eval_ref.Panel((k, as_rows(v)) for k, v in part["mid"].items()),
            "flow": eval_ref.Panel((k, as_rows(v)) for k, v in part["flow"].items()),
            "index": as_rows(part["index"]),
        })
        want = dict(want_groups["features"], **want_groups["labels"])
        for name in want:
            want_panel = {
                k: pd.Series([v for _, v in rows], index=pd.to_datetime([t for t, _ in rows], unit="ns", utc=True),
                             dtype="float64")
                for k, rows in want[name].items() if rows
            }
            got_panel = {k: v.set_axis(v.index.as_unit("ns") if hasattr(v.index, "as_unit") else v.index)
                         for k, v in got[name].items()}
            ok, rows, _ = same_panels("`%s` against the reference from %s" % (name, pd.Timestamp(a, tz="UTC")),
                                      got_panel, want_panel)
            if not ok:
                return False, 0, 0
            compared += rows
    return True, len(starts), compared


# --- 4. the promise ---


def changed_after(rng, panel, cut, keep_at):
    """A panel that keeps every row at or before the cut and differs
    after it. For each stock, one of: its later rows gone, so it stops at
    the cut or never appears; its later values changed and some of its
    later rows gone; or left as it was. A row at `keep_at`, the end of
    the sample, is always kept, with another value."""
    other = {}
    for symbol, series in panel.items():
        stamps = series.index.asi8
        later = np.flatnonzero(stamps > cut)
        if not len(later):
            other[symbol] = series
            continue
        choice = rng.random()
        values = series.to_numpy(dtype="float64").copy()
        keep = np.ones(len(series), dtype=bool)
        if choice < 0.35:
            keep[later] = False
        elif choice < 0.85:
            values[later] = values[later] * rng.uniform(0.5, 1.5, len(later)) + rng.uniform(-1, 1, len(later))
            keep[later] = rng.random(len(later)) > 0.3
        if stamps[-1] == keep_at:
            keep[-1] = True
            values[-1] = values[-1] + 1.0
        changed = pd.Series(values[keep], index=series.index[keep])
        if len(changed):
            other[symbol] = changed
    return other


def before(panel, known):
    return {k: v[v.index <= known] for k, v in panel.items() if len(v) and v.index[0] <= known}


def check_promise(run, got, mid, flow, index, cuts, seed=0):
    """Returns (ok, cuts, rows that stayed identical, cuts at which some
    output changed later, cuts at which the label's leak showed, stocks
    stopped or removed across the cuts)."""
    rng = np.random.default_rng(seed)
    end = max(max(s.index.asi8[-1] for s in mid.values()), max(s.index.asi8[-1] for s in flow.values()),
              index.index.asi8[-1])
    stamps = index.index.asi8
    first, last = int(stamps[0]) + 600 * SECOND, int(stamps[-1]) - 600 * SECOND
    identical = moved = shown = gone = 0
    for number in range(cuts):
        inside = stamps[(stamps > first) & (stamps < last)]
        cut = int(inside[rng.integers(len(inside))]) - 1 if number % 2 else int(rng.integers(first, last))
        other_mid = changed_after(rng, mid, cut, end)
        other_flow = changed_after(rng, flow, cut, end)
        gone += sum(1 for k, v in mid.items() if v.index.asi8[-1] > cut
                    and (k not in other_mid or other_mid[k].index.asi8[-1] <= cut))
        later = np.flatnonzero(stamps > cut)
        values = index.to_numpy(dtype="float64").copy()
        values[later] = values[later] * rng.uniform(0.9, 1.1, len(later))
        again = outputs(run(other_mid, other_flow, pd.Series(values, index=index.index)))
        cut_time = pd.Timestamp(cut, tz="UTC")
        changed_later = False
        for name, panel in got.items():
            lag = LABEL_LAG if name == "fwd_ret" else 0
            known = cut_time - pd.Timedelta(lag)
            ok, rows, _ = same_panels("`%s` with the day changed after %s" % (name, cut_time),
                                      before(panel, known), before(again[name], known), exact=True)
            if not ok:
                print("THE FUTURE LEAKED: the two days agree on every row up to the cut")
                return False, 0, 0, 0, 0, 0
            identical += rows
            if any(k not in again[name] or not v.equals(again[name][k]) for k, v in panel.items()):
                changed_later = True
        moved += changed_later
        # Testing the test: the label is late by design. Read as a feature, it must show.
        a, b = before(got["fwd_ret"], cut_time), before(again["fwd_ret"], cut_time)
        if set(a) != set(b) or any(not a[k].equals(b[k]) for k in a):
            shown += 1
    return True, cuts, identical, moved, shown, gone


# --- everything ---


def main():
    args = sys.argv[1:]
    quick = "--quick" in args
    require_tape = "--require-tape" in args
    if any(a not in ("--quick", "--require-tape") for a in args):
        print("usage: diff_panel.py [--quick] [--require-tape]")
        return 2
    days = itch_inputs.panel_days()
    if not days:
        print(itch_inputs.HOW_TO_EXPORT_PANEL)
        return 2
    if not check_rule():
        return 1
    for day in days:
        mid, flow, index, description = itch_inputs.load_panel(day)
        label = "%d stocks on %s" % (len(description["stocks"]), day)

        tape_path = os.path.join(export_itch.TAPES, description["tape"])
        if os.path.exists(tape_path):
            if not check_fresh(tape_path, mid, flow, index, description):
                return 1
            if not quick and not check_choice(tape_path, description):
                return 1
            ok, picked = check_rows(tape_path, mid, flow, index, description, 1 if quick else 5)
            if not ok:
                return 1
            print("%s: the exporter writes this panel again; %sthe rows of %s and of the index %s equal "
                  "a second reading of the tape"
                  % (label, "" if quick else "the stocks are the ones the rule picks from a second count; ",
                     ", ".join(picked), description["index"]["symbol"]))
        elif require_tape:
            print("%s: the tape %s is not in %s, and --require-tape was given"
                  % (label, description["tape"], export_itch.TAPES))
            return 1
        else:
            print("%s: the tape %s is not here, so the export itself was not checked" % (label, description["tape"]))

        # The tape has been read twice by now, about 660 MB each time. Let it go.
        export_itch.read_tape.cache_clear()
        diff_itch.tape_bytes.cache_clear()
        gc.collect()

        code = itch_inputs.compile_pipeline(PROGRAM)
        namespace = {}
        exec(compile(code, "generated.py", "exec"), namespace)
        run = namespace["run"]
        started = time.perf_counter()
        got = outputs(run(mid, flow, index))
        took = time.perf_counter() - started
        total = sum(len(v) for panel in got.values() for v in panel.values())
        infinite = sum(int(np.isinf(v.to_numpy()).sum()) for panel in got.values() for v in panel.values())

        hand = outputs(many_by_hand.by_hand(mid, flow, index))
        compared, worst = 0, 0.0
        for name in got:
            ok, rows, largest = same_panels("%s: `%s` against the hand-written version" % (label, name),
                                            got[name], hand[name])
            if not ok:
                return 1
            compared += rows
            worst = max(worst, largest)
        print("%s, %s: %d outputs with %d rows in all, %d of them infinite; by hand agrees on all %d rows "
              "(largest difference %.3g)" % (label, PROGRAM, len(got), total, infinite, compared, worst))
        del hand
        gc.collect()

        with open(os.path.join(ROOT, "examples", PROGRAM), encoding="utf-8") as f:
            src = f.read()
        assert src.count("top(trades, 100)") == 1
        src_fewer = src.replace("top(trades, 100)", "top(trades, %d)" % FEWER)
        code_fewer, message = itch_inputs.compile_source(src_fewer)
        if code_fewer is None:
            print("htoc rejected the program with a smaller `top`:\n" + message)
            return 1
        ok, stretches, rows = check_reference(code_fewer, eval_ref.parse(src_fewer), mid, flow, index, description, quick)
        if not ok:
            return 1
        print("%s: the reference agrees on %d stretches of %d seconds for 8 stocks, %d rows"
              % (label, stretches, STRETCH // SECOND, rows))

        ok, cuts, identical, moved, shown, gone = check_promise(run, got, mid, flow, index, 2 if quick else 10)
        if not ok:
            return 1
        print("%s: with the day changed after each of %d cuts, %d stocks stopped or never appeared, and all "
              "%d rows known by the cut stayed identical; later outputs changed at %d cuts and the label's "
              "leak showed at %d" % (label, cuts, gone, identical, moved, shown))
        if shown == 0:
            print("the label never showed its leak, so this check cannot see one")
            return 1
        print("%s: one run of the compiled program over the whole day took %.1f s" % (label, took))
    return 0


if __name__ == "__main__":
    sys.exit(main())
