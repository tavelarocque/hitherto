#!/usr/bin/env python3
"""Random programs in compiled Rust and C++20, every output against pandas.

The checks of the native backends run programs written by hand. This takes
the random ones of scripts/check_random_leaks.py, with every operator, every
kind of input and expressions one inside another, puts a batch of them into
one program so that each language is built once, and runs it on random
samples. Rows have to be the same as in pandas. Values may differ in the last
digits, and where a value rests on those (see scripts/check_random_live.py)
it is not compared. Nor is a value that differs in an output that puts an
infinite value into a window: pandas' windows pass over it (docs/19).

    python3 scripts/check_random_native.py [--only rust|cpp] [batches] [seed]
"""

import os
import random
import re
import shutil
import sys
import tempfile
import warnings

import numpy as np
import pandas as pd

HERE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.dirname(HERE)
sys.path.insert(0, HERE)
sys.path.insert(0, ROOT)
sys.path.insert(0, os.path.join(ROOT, "runtime"))

import check_native_operators as native  # noqa: E402
import check_random_leaks as leaks  # noqa: E402
import check_random_live as live  # noqa: E402
import diff_emit as d  # noqa: E402
import hitherto  # noqa: E402
import hto_rt  # noqa: E402

PROGRAMS = 40  # in a batch
SAMPLES = 3


def batch(rng):
    """Random programs side by side as one, each name with its program's number
    in front. The number input is a number written out."""
    lines, decls = [leaks.FUNCTIONS.strip()], []
    for n in range(PROGRAMS):
        src, some = leaks.random_program(rng)
        body = src[len(leaks.FUNCTIONS):]
        names = [decl["name"] for decl in some] + re.findall(r"(?m)^label (\w+)", body)
        body = re.sub(r"\b(%s)\b" % "|".join(names), lambda m: "n%d_%s" % (n, m[1]), body)
        body = body.replace("input n%d_k : Num" % n, "let n%d_k = %s" % (n, rng.choice(["2", "0.5", "3"])))
        lines.append(body.strip())
        decls += [dict(decl, name="n%d_%s" % (n, decl["name"])) for decl in some if decl["type_struct"][0] != "num"]
    return "\n".join(lines) + "\n", decls


def infinite_on_the_way(src, output, decls, data):
    """Whether an infinite value goes into any window or running sum on the
    way to this output, in pandas."""
    number = output.split("_")[0] + "_"
    lines = [line for line in src.splitlines() if line.startswith("fn") or number in line]
    last = next(i for i, line in enumerate(lines) if line.startswith("label %s =" % output))
    code, found = {}, []
    exec(compile(hitherto.compile("\n".join(lines[: last + 1]) + "\n").python, "random.hto", "exec"), code)

    def look(x):
        if isinstance(x, dict):
            any(look(s) for s in x.values())
        elif isinstance(x, pd.Series) and np.isinf(x.to_numpy(dtype="float64")).any():
            found.append(True)

    def watched(f):
        def g(*args, **kwargs):
            for a in args:
                look(a)
            return f(*args, **kwargs)
        return g

    places = [(hto_rt, name) for name in ("paired", "zscore", "minmax", "ewm", "bar", "bar_panel", "across")] + [(pd.Series, "rolling")]
    was = [getattr(at, name) for at, name in places]
    for (at, name), f in zip(places, was):
        setattr(at, name, watched(f))
    try:
        leaks.run(code, [decl for decl in decls if decl["name"].startswith(number)], data)
    finally:
        for (at, name), f in zip(places, was):
            setattr(at, name, f)
    return bool(found)


def as_pandas(value):
    if isinstance(value, leaks.Revisions):
        return value.frame()
    if isinstance(value, d.eval_ref.Panel):
        return {k: d.to_series(rows) for k, rows in value.items()}
    if isinstance(value, d.eval_ref.Universe):
        return {k: d.to_stamps(stamps) for k, stamps in value.items()}
    return d.to_series(value)


def read(exe, tmp, prog, values):
    """{output, with [symbol] for a panel: rows} from a native program."""
    inp, out = os.path.join(tmp, "in.bin"), os.path.join(tmp, "out.bin")
    native.write_inputs(inp, prog, values)
    native.subprocess.run([exe, inp, out], cwd=tmp, check=True)
    got = {}
    with open(out, "rb") as f:
        for name in native.outputs(prog):
            one = native.kind_of(prog.types[name]) == "Stream"
            some = {name: native.read_stream_bin(f)} if one else {
                "%s[%s]" % (name, k): r for k, r in native.read_panel_bin(f).items()}
            got.update({k: list(zip(ts.tolist(), val.tolist())) for k, (ts, val) in some.items() if len(ts)})
    return got


def main():
    args = sys.argv[1:]
    only = args.pop(args.index("--only") + 1) if "--only" in args else None
    args = [a for a in args if a != "--only"]
    batches = int(args[0]) if args else 1
    seed = int(args[1]) if len(args) > 1 else 0
    warnings.simplefilter("ignore")
    tools = [("rust", native.find_rustc, native.build_rust), ("cpp", native.find_cxx, native.build_cpp)]
    rows = {name: 0 for name, _, _ in tools if only in (None, name)}
    count = excused = infinite = 0
    for b in range(batches):
        rng = random.Random("native %d %d" % (seed, b))
        src, decls = batch(rng)
        code = {}
        prog = hitherto.compile(src, name="random.hto")
        exec(compile(prog.python, "random.hto", "exec"), code)
        count += len(native.outputs(prog))
        lines = dict(re.findall(r"(?m)^label (\w+) = (.*)$", src))
        with tempfile.TemporaryDirectory(prefix="hto-random-native-") as tmp:
            shutil.copy2(os.path.join(ROOT, "runtime", "hto_rt.rs"), os.path.join(tmp, "hto_rt.rs"))
            built = [(name, *build(find(), tmp, "random", src)) for name, find, build in tools if name in rows]
            for _ in range(SAMPLES):
                cut = d.random_cut(rng)
                data = d.random_inputs(rng, decls, cut)
                for decl in decls:
                    if decl["type_struct"][0] == "bitemporal":
                        data[decl["name"]] = leaks.random_revisions(rng, decl["type_struct"][1], cut)
                want = {k: r for k, r in leaks.run(code, decls, data).items() if r}
                values = {k: as_pandas(v) for k, v in data.items()}
                for name, nprog, exe in built:
                    got = read(exe, tmp, nprog, values)
                    problems = []
                    for key in sorted(set(want) | set(got)):
                        x, y = want.get(key, []), got.get(key, [])
                        rows[name] += len(x)
                        if d.same_stream(x, y, exact=False):
                            continue
                        apart = [i for i, (p, q) in enumerate(zip(x, y)) if not d.same_stream([p], [q], exact=False)]
                        if [t for t, _ in x] == [t for t, _ in y] and live.unsettled(
                                rng, lambda: leaks.run(code, decls, data), key, apart):
                            excused += len(apart)
                            continue
                        if [t for t, _ in x] == [t for t, _ in y] and infinite_on_the_way(src, d.output_of(key), decls, data):
                            infinite += 1
                            continue
                        problems.append("%s = %s\n%s" % (key, lines[d.output_of(key)], live.first_difference(x, y)))
                    if problems:
                        print("%s, batch %d of seed %d: %d outputs differ from pandas\n%s\n\nthe program:\n%s" % (
                            name, b, seed, len(problems), "\n".join(problems[:8]), src if "--source" in sys.argv else "(add --source)"))
                        return 1
    total = sum(rows.values())
    assert excused < total / 1000, "%d of %d values excused" % (excused, total)
    print("random programs native: %d outputs of %d random programs on %d samples each, as in pandas: %s; %d values rest on "
          "the last digit and %d series on an infinity, and are not compared" % (count, batches * PROGRAMS, SAMPLES,
                                                    ", ".join("%s %s rows" % (k, format(v, ",")) for k, v in rows.items()), excused, infinite))
    return 0


if __name__ == "__main__":
    sys.exit(main())
