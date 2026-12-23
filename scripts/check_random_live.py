#!/usr/bin/env python3
"""Random features in the live engine, fed one row at a time.

scripts/check_random_leaks.py runs its random programs in pandas, which sees
the whole sample at once. The live engine of the Python streaming backend sees
one row at a time, so it cannot read a row it has not been given. What can go
wrong there is the other way round: a row let out too soon, before the rows
that settle it have come, and then wrong or let out twice. This takes each
feature of the random programs the engine accepts, feeds it in live mode in
time order, and asks three things:

1. All that came out, once the sample is over, is what pandas gives: the same
   rows, each once and in order, with the same values. A row let out too soon
   shows here, since pandas knew the rest of the sample.
2. The same on a second sample that agrees with the first up to a cut and
   differs after it, and what had come out before the first new row is the
   same in both.
3. Rows do come out along the way and not all at the end.

The two add things up differently, so their values differ in the last digits,
and a `sqrt`, a comparison or a rank can blow that up: a z-score of 0 in one
and -1e-17 in the other has a root in the first and none in the second. A
value that differs is excused only if pandas does not settle it either: noise
of 1e-13 on what its own functions return, or rounding it to 12 digits,
changes that very value. The rows
themselves have to match always, and few values may be excused. A feature with
an infinite value on the way is not compared where it differs: pandas' own
windows pass over infinities and the engine's do not.

A feature that uses something the engine does not do, such as `as_of` or a
`where` over a panel and a stream, has to be refused with a message, and is
counted.

    python3 scripts/check_random_live.py            # 300 programs, seed 0
    python3 scripts/check_random_live.py 3000 7     # 3000 programs, seed 7
"""

import os
import random
import re
import sys
import warnings

import numpy as np

HERE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.dirname(HERE)
sys.path.insert(0, HERE)
sys.path.insert(0, ROOT)
sys.path.insert(0, os.path.join(ROOT, "runtime"))

import check_random_leaks as leaks  # noqa: E402
import diff_emit as d  # noqa: E402
import hitherto  # noqa: E402
import hto_rt  # noqa: E402
import hto_rt_stream  # noqa: E402
from hitherto import checker, emit  # noqa: E402

MAX_ROWS = 1500  # rows a sample may have: the engine is run a row at a time


NOISY = ("rolling_sum", "rolling_mean", "rolling_std", "paired", "zscore", "minmax", "ewm", "bar", "bar_panel", "across")


class Infinite(Exception):
    """An infinite value came up on the way to a value that differs."""


def watch_for_infinity():
    """A list that gets an entry when any operator of the live engine gives
    an infinite value."""
    found = []
    plain = hto_rt_stream.Node._emit

    def watched(self, ts_ns, val):
        if val in (np.inf, -np.inf) and not found:
            found.append(ts_ns)
        plain(self, ts_ns, val)

    hto_rt_stream.Node._emit = watched
    return found


def with_noise(rng, snap):
    """Has the pandas runtime add a little noise to what its functions
    return, or with `snap` round it, so that values a digit apart are equal.
    Gives back what undoes it."""
    was = {name: getattr(hto_rt, name) for name in NOISY}
    noise = np.random.default_rng(rng.randrange(2**32))

    def shaken(x):
        if isinstance(x, dict):
            return {k: shaken(s) for k, s in x.items()}
        if snap:
            with np.errstate(all="ignore"):
                unit = 10.0 ** (np.floor(np.log10(np.maximum(x.abs(), 1e-3))) - snap)
            return (x / unit).round() * unit
        return x + noise.uniform(-1e-13, 1e-13, len(x)) * np.maximum(1.0, x.abs())

    for name, f in was.items():
        setattr(hto_rt, name, lambda *a, _f=f, **k: shaken(_f(*a, **k)))
    return lambda: [setattr(hto_rt, name, f) for name, f in was.items()]


def unsettled(rng, run, key, at):
    """Whether pandas' own value at each of these row numbers moves with the noise."""
    plain = run().get(key, [])
    left = set(at)
    for snap in (0, 0, 0, 0, 12, 11):
        undo = with_noise(rng, snap)
        try:
            shaken = run().get(key, [])
        finally:
            undo()
        left -= {i for i in left if i < len(shaken) and not d.same_stream([plain[i]], [shaken[i]], exact=False)}
        if not left:
            return True
    return False


def one_feature(src, name):
    """The program with `name` as its one feature, and what comes before it as `let`."""
    lines = []
    for line in src.splitlines():
        m = re.match(r"label (\w+) = (.*)", line)
        if not m:
            lines.append(line)
        elif m[1] == name:
            lines.append("feature %s = %s" % (name, m[2]))
            break
        else:
            lines.append("%s %s = %s" % ("label" if len(lines) % 2 else "let", m[1], m[2]))
    return "\n".join(lines) + "\n"


INFINITE = watch_for_infinity()


def pushes(decls, data):
    """Every row of every input, in time order."""
    rows = []
    for decl in decls:
        name, value = decl["name"], data[decl["name"]]
        if isinstance(value, d.eval_ref.Panel):
            rows += [(t, "panel", name, k, v) for k in sorted(value) for t, v in value[k]]
        elif isinstance(value, d.eval_ref.Universe):
            rows += [(t, "universe", name, k, None) for k in sorted(value) for t in value[k]]
        elif isinstance(value, list):
            rows += [(t, "stream", name, None, v) for t, v in value]
    return sorted(rows, key=lambda r: r[0])


def feed(prog, name, rows, numbers, until):
    """({output: rows}, how many rows had come out before the end, {output: rows}
    that had come out when the last row stamped at or before `until` was in)."""
    engine = prog.stream(**numbers)
    engine.live = True
    out, early = {}, None

    def take():
        got = engine.drain()[name]
        for key, some in ({name: got} if isinstance(got, list) else {"%s[%s]" % (name, k): r for k, r in got.items()}).items():
            out.setdefault(key, []).extend(some)

    for t, kind, inp, symbol, value in rows:
        if early is None and t > until:
            early = {k: list(r) for k, r in out.items()}
        if kind == "stream":
            engine.push(inp, t, value)
        elif kind == "panel":
            engine.push_panel(inp, symbol, t, value)
        else:
            engine.push_universe(inp, symbol, t)
        take()
    before_end = sum(map(len, out.values()))
    if early is None:
        early = {k: list(r) for k, r in out.items()}
    engine.flush()
    take()
    return {k: r for k, r in out.items() if r}, before_end, {k: r for k, r in early.items() if r}


def check_feature(rng, src, name, prog, decls):
    """(rows compared, rows that came out before the end, values excused), or None if skipped."""
    pandas = hitherto.compile(src, name="random.hto")
    code = {}
    exec(compile(pandas.python, "random.hto", "exec"), code)
    cut = d.random_cut(rng)
    data = d.random_inputs(rng, decls, cut)
    for decl in decls:
        if decl["type_struct"][0] == "bitemporal":
            data[decl["name"]] = leaks.random_revisions(rng, decl["type_struct"][1], cut)
    other = d.changed_after(rng, decls, data, cut)
    # The batch sample ends with the last row of a stream or a panel. A member
    # row moves the live clock too, so none may come later than that here.
    for one in (data, other):
        end = d.end_of_sample(one) or 0
        for value in one.values():
            if isinstance(value, d.eval_ref.Universe):
                for k in value:
                    value[k] = [t for t in value[k] if t <= end]
    numbers = {decl["name"]: data[decl["name"]] for decl in decls if decl["type_struct"][0] == "num"}
    samples = [pushes(decls, one) for one in (data, other)]
    if max(map(len, samples)) > MAX_ROWS:
        return None
    # The engine is fed by stamp, so its two runs are alike up to the last
    # stamp before the first row that is not in both samples.
    same = 0
    while same < min(map(len, samples)) and repr(samples[0][same]) == repr(samples[1][same]):
        same += 1
    first_new = min((s[same][0] for s in samples if same < len(s)), default=None)
    until = first_new - 1 if first_new is not None else 2**62
    compared = live = excused = 0
    INFINITE.clear()
    earlies = []
    for one, rows in zip((data, other), samples):
        try:
            want = {k: r for k, r in leaks.run(code, decls, one).items() if d.output_of(k) == name and r}
        except hto_rt.TooManyBars:
            return None
        got, before_end, early = feed(prog, name, rows, numbers, until)
        earlies.append(early)
        for key in sorted(set(want) | set(got)):
            a, b = want.get(key, []), got.get(key, [])
            if d.same_stream(a, b, exact=False):
                compared += len(a)
                continue
            if INFINITE:
                raise Infinite
            apart = [i for i, (x, y) in enumerate(zip(a, b)) if not d.same_stream([x], [y], exact=False)]
            if [t for t, _ in a] != [t for t, _ in b] or not unsettled(rng, lambda: leaks.run(code, decls, one), key, apart):
                raise AssertionError("%s\nthe live engine and pandas differ on `%s`:\n%s" % (src, key, first_difference(a, b)))
            compared += len(a)
            excused += len(apart)
        live += before_end
    if repr(earlies[0]) != repr(earlies[1]):
        raise AssertionError("%s\nwhat came out by %d is not the same in two samples that agree until then" % (src, until))
    return compared, live, excused


def first_difference(a, b):
    for i in range(max(len(a), len(b))):
        x, y = (s[i] if i < len(s) else None for s in (a, b))
        if x is None or y is None or not d.same_stream([x], [y], exact=False):
            return "  row %d of %d and %d: pandas %r, live %r\n  before it: %r" % (i, len(a), len(b), x, y, a[max(0, i - 2):i])


def main():
    count = int(sys.argv[1]) if len(sys.argv) > 1 else 300
    seed = int(sys.argv[2]) if len(sys.argv) > 2 else 0
    warnings.simplefilter("ignore")
    ran = refused = rows = live = excused = infinite = 0
    seen = {}
    for i in range(count):
        src, decls = leaks.random_program(random.Random("%d %d" % (seed, i)))
        for decl, value in hitherto.api._checked(src, "random.hto"):
            if decl["word"] != "label" or not checker.lag_at_most(value[2], 0):
                continue
            name = decl["name"]
            one = one_feature(src, name)
            try:
                prog = hitherto.compile(one, name="random.hto", backend="stream")
            except emit.Unchecked as e:
                assert str(e).strip(), one
                refused += 1
                continue
            try:
                got = check_feature(random.Random("%d %d %s" % (seed, i, name)), one, name, prog, decls)
            except Infinite:
                infinite += 1
                continue
            except Exception:
                print("program %d of seed %d, feature %s:\n%s" % (i, seed, name, one))
                raise
            if got is None:
                continue
            ran += 1
            rows += got[0]
            live += got[1]
            excused += got[2]
            for word in set(re.findall(r"\b[a-z_]+(?=\()", one[one.index("input "):])):
                seen[word] = seen.get(word, 0) + 1
    if count >= 300:
        needed = ("shift", "lead", "rolling", "paired", "bar", "asof", "zscore", "minmax", "ewm", "fill", "across",
                  "present", "top", "where", "clip", "abs", "gt")
        assert not [w for w in needed if not seen.get(w)], "never drawn: %s" % [w for w in needed if not seen.get(w)]
        assert live > rows / 2, "only %d of %d rows came out before the end" % (live, rows)
        assert excused < rows / 1000, "%d of %d values excused" % (excused, rows)
        assert infinite < ran / 20, "%d of %d features left out for an infinite value" % (infinite, ran)
    print("random features live: %d features fed row by row on two samples each, %d rows as in pandas, %.0f%% of them out "
          "before the end; what came out before the samples part is the same in both; %d values rest on the last digit and %d features on an infinity, and are not compared; %d features refused with a message"
          % (ran, rows, 100.0 * live / max(rows, 1), excused, infinite, refused))


if __name__ == "__main__":
    main()
