#!/usr/bin/env python3
"""Random programs over every operator, each asked whether it reads the
future sooner than its lag says.

scripts/diff_emit.py asks this too, of programs both compilers take. The
OCaml compiler has no Bitemporal, no `as_of`, `where`, `clip`,
comparison, `ewm` or function, so no random program there has one, and
in docs/57 a leak was found in just that part. This script needs no
OCaml, and draws from everything the Python compiler takes: every kind
of input, with lags above and below zero, a shift or a lead at any
place, and names, functions and expressions one inside another.

Every line of a program is a label, or a feature where the checker allows
it, and is held to the lag the checker gave it. The program runs on two
data sets that agree on every row and every revision available by a cut
T and differ after it. For an output with lag L every row stamped t with
t + L at or before T must be the same in both, value for value.

Two more things are asked of each program. The lag of every name in the
typed IR, from which the Rust and C++20 programs are made, has to be the
checker's. And the test is tested: an output with a lag above zero is
compared as if its lag were zero, and the difference has to show in some
of them, for each operator.

    python3 scripts/check_random_leaks.py            # 300 programs, seed 0
    python3 scripts/check_random_leaks.py 5000 7     # 5000 programs, seed 7
"""

import os
import random
import re
import sys
import warnings

HERE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.dirname(HERE)
sys.path.insert(0, HERE)
sys.path.insert(0, ROOT)
sys.path.insert(0, os.path.join(ROOT, "runtime"))

import pandas as pd  # noqa: E402

import diff_emit as d  # noqa: E402
import hitherto  # noqa: E402
import hto_rt  # noqa: E402
from hitherto import checker, ir  # noqa: E402

MS, S = 10**6, 10**9
GRIDS = (None, S, 2 * S)
FUTURES = 3  # different futures tried for each program
FUNCTIONS = """fn ret(s, w) = s / shift(s, w) - 1
fn there_and_back(s, w) = lead(shift(s, w), w)
fn known_then(c, b, w) = as_of(shift(c, w), b)
"""
CALLS = ("ret", "there_and_back", "known_then")
OPERATORS = ("shift", "lead", "rolling", "paired", "bar", "asof", "as_of", "zscore", "minmax", "ewm", "fill", "across",
             "present", "top", "where", "clip", "abs", "gt") + CALLS


class Revisions:
    """What a Bitemporal input holds: (event time, time known, value) rows, in any order."""

    def __init__(self, rows):
        self.rows = rows

    def frame(self):
        event, known, value = zip(*self.rows) if self.rows else ((), (), ())
        return pd.DataFrame({"event_ts": d.to_stamps(event), "known_ts": d.to_stamps(known), "value": list(value)})


def text_of(ns):
    return checker.lag_text(ns)


class Writer:
    """Writes expressions of a wanted kind and grid from the names there are."""

    def __init__(self, rng):
        self.rng = rng
        self.names = []  # (name, kind, grid)

    def pick(self, *choices):
        return self.rng.choice(choices)

    def names_of(self, kind, grid):
        return [n for n, k, g in self.names if (k, g) == (kind, grid)]

    def span(self, grid):
        """A duration that a shift or a window may have on this grid."""
        if grid is None:
            return text_of(self.pick(MS, 5 * MS, 500 * MS, S, 2 * S, 3 * S, 7 * S))
        return text_of(self.pick(1, 1, 2, 3, 5) * grid)

    def how(self):
        return self.pick("sum", "mean", "std", "min", "max", "count", "first", "last")

    def least(self):
        return self.pick("", "", "", ", 1", ", 2", ", 4")

    def leaf(self, kind, grid):
        names = self.names_of(kind, grid)
        if names:
            return self.rng.choice(names)
        if kind == "universe":
            return "present(%s)" % self.leaf("panel", grid)
        return "bar(%s, %s, %s)" % (self.leaf(kind, None), text_of(grid), self.how())

    def universe(self, grid, depth):
        roll = self.rng.random()
        if depth <= 0 or roll < 0.25:
            return self.leaf("universe", grid)
        if roll < 0.45:
            return "present(%s)" % self.series("panel", grid, depth - 1)
        if roll < 0.70:
            return "top(%s, %d)" % (self.series("panel", grid, depth - 1), self.pick(1, 2, 3))
        if roll < 0.73:
            return "ever(%s)" % self.series("panel", grid, depth - 1)
        return "%s(%s, %s)" % (self.pick("shift", "lead"), self.universe(grid, depth - 1), self.span(grid))

    def kinds(self, kind, count, numbers=False):
        """Kinds for the arguments of a function that gives `kind`: for a
        panel at least one is a panel."""
        kinds = [self.pick("stream", "panel") if kind == "panel" else "stream" for _ in range(count)]
        if numbers:
            kinds = [self.pick("num", k, k) for k in kinds]
        kinds[self.rng.randrange(count)] = kind
        return kinds

    def args(self, kinds, grid, depth):
        return [self.pick("0", "1", "-2", "0.5", "k") if k == "num" else self.series(k, grid, depth) for k in kinds]

    def series(self, kind, grid, depth):
        """An expression of this kind on this grid."""
        rng = self.rng
        if depth <= 0 or rng.random() < 0.12:
            return self.leaf(kind, grid)

        def one(k=kind, g=grid):
            return self.series(k, g, depth - 1)

        shapes = ["shift", "lead", "lead", "rolling", "rolling", "paired", "asof", "as_of", "as_of", "zscore", "minmax",
                  "ewm", "fill", "where", "clip", "math", "cmp", "arith", "arith", "call"]
        if grid is not None:
            shapes += ["bar", "bar", "bar", "across", "across", "across"]
        elif kind == "stream":
            shapes += ["latest_revision"] if rng.random() < 0.3 else []
        shape = rng.choice(shapes)
        if shape in ("shift", "lead"):
            return "%s(%s, %s)" % (shape, one(), self.span(grid))
        if shape == "rolling":
            return "rolling(%s, %s, %s, %s%s)" % (one(), self.span(grid), self.pick("trailing", "centred"), self.how(), self.least())
        if shape == "paired":
            a, b = self.args(self.kinds(kind, 2), grid, depth - 1)
            return "paired(%s, %s, %s, %s, %s%s)" % (
                a, b, self.span(grid), self.pick("trailing", "centred"), self.pick("cov", "corr", "beta"), self.least())
        if shape == "asof":
            a, b = self.kinds(kind, 2)
            end = ", forward" if rng.random() < 0.06 else ""
            return "asof(%s, %s%s)" % (one(a), one(b, rng.choice(GRIDS)), end)
        if shape == "as_of":
            return "as_of(%s, %s)" % (one(), self.pick("rev", "rev_s"))
        if shape in ("zscore", "minmax"):
            return "%s(%s, %s)" % (shape, one(), "full_sample" if rng.random() < 0.06 else "expanding")
        if shape == "ewm":
            return "ewm(%s, %s, %s)" % (one(), self.span(None), self.pick("mean", "std"))
        if shape == "fill":
            a, b = self.kinds(kind, 2)
            return "fill(%s, %s)" % (one(a), self.pick("0", one(b), one(b)) if a == kind else one(b))
        if shape in ("where", "clip"):
            return "%s(%s)" % (shape, ", ".join(self.args(self.kinds(kind, 3, numbers=True), grid, depth - 1)))
        if shape == "math":
            return "%s(%s)" % (self.pick("abs", "log", "exp", "sqrt", "sign"), one())
        if shape == "cmp":
            args = self.args(self.kinds(kind, 2, numbers=True), grid, depth - 1)
            return "%s(%s)" % (self.pick("gt", "ge", "lt", "le", "eq", "ne"), ", ".join(args))
        if shape == "arith":
            a, b = self.args(self.kinds(kind, 2, numbers=True), grid, depth - 1)
            return self.pick("(%s) %s (%s)", "-((%s) %s (%s))") % (a, self.pick("+", "-", "*", "/"), b)
        if shape == "call":
            name = rng.choice(CALLS)
            return "%s(%s%s, %s)" % (name, one(), ", rev" if name == "known_then" else "", self.span(grid))
        if shape == "latest_revision":
            return "latest_revision(rev)"
        if shape == "bar":
            inner = rng.choice([g for g in GRIDS if g is None or grid % g == 0])
            return "bar(%s, %s, %s%s)" % (one(kind, inner), text_of(grid), self.how(), self.pick("", "", ", at_start"))
        how = self.pick("rank", "demean", "zscore") if kind == "panel" else self.pick("mean", "sum", "count")
        return "across(%s, %s, %s)" % (one("panel"), self.universe(grid, depth - 1), how)


def random_program(rng):
    """(source, the inputs as diff_emit's data makers want them). Every
    line after the inputs is a label."""
    w = Writer(rng)
    lines, decls = [], []

    def add(name, kind, grid, lag):
        words = {"stream": "Stream", "panel": "Panel", "universe": "Universe"}[kind]
        lines.append("input %s : %s[%s, lag %s]" % (name, words, checker.grid_text(grid), text_of(lag)))
        decls.append({"word": "input", "name": name, "type_struct": (kind, grid, lag)})
        w.names.append((name, kind, grid))

    def lag(grid):
        """Mostly zero, now and then late, now and then known ahead of its stamp."""
        return rng.choice([0, 0, 0, 5 * MS, 2 * S, -S, -3 * S])

    add("a", "stream", None, lag(None))
    add("p", "panel", None, lag(None))
    for name, kind, grid in (("b", "stream", None), ("c", "stream", S), ("e", "stream", 2 * S), ("q", "panel", S),
                             ("r", "panel", None), ("u", "universe", S), ("v", "universe", 2 * S)):
        if rng.random() < 0.4:
            add(name, kind, grid, lag(grid))
    for name, grid in (("rev", None), ("rev_s", S)):
        lines.append("input %s : Bitemporal[%s]" % (name, checker.grid_text(grid)))
        decls.append({"word": "input", "name": name, "type_struct": ("bitemporal", grid)})
    lines.append("input k : Num")
    decls.append({"word": "input", "name": "k", "type_struct": ("num",)})
    for i in range(rng.randint(2, 5)):
        kind, grid = rng.choice(["stream", "panel"]), rng.choice(GRIDS)
        lines.append("label x%d = %s" % (i, w.series(kind, grid, rng.choice([1, 2, 2, 3, 3, 4]))))
        w.names.append(("x%d" % i, kind, grid))
    return FUNCTIONS + "\n".join(lines) + "\n", decls


def random_revisions(rng, grid, cut):
    """Moments spread over the sample and round the cut, each published
    once or several times, late, at once or ahead of time."""
    rows = []
    for event in d.random_stamps(rng, grid, d.BASE, d.BASE + d.SPAN, cut)[:80]:
        for _ in range(rng.choice([1, 1, 2, 3])):
            rows.append((event, event + rng.choice([0, 0, MS, S, 4 * S, 30 * S, -2 * S]), d.random_value(rng)))
    rng.shuffle(rows)
    return Revisions(rows)


def revisions_changed_after(rng, grid, old, cut):
    """The revisions known by the cut, in the order they were in, among
    others published after it, which may be about any moment."""
    rows = [r for r in old.rows if r[1] <= cut]
    events = [r[0] for r in old.rows] or [cut // S * S]
    for _ in range(rng.choice([0, 3, 15])):
        event = rng.choice(events) if rng.random() < 0.7 else (cut // S + rng.randint(-9, 9)) * S
        known = cut + rng.choice([1, MS, S, 2 * S, 5 * S, 60 * S])
        rows.insert(rng.randint(0, len(rows)), (event, known, d.random_value(rng)))
    return Revisions(rows)


def run(code, decls, data):
    """{output: stream}, with a panel as one entry for each symbol."""
    args = {}
    for decl in decls:
        value = data[decl["name"]]
        if isinstance(value, Revisions):
            value = value.frame()
        elif isinstance(value, d.eval_ref.Panel):
            value = {k: d.to_series(rows) for k, rows in value.items()}
        elif isinstance(value, d.eval_ref.Universe):
            value = {k: d.to_stamps(stamps) for k, stamps in value.items()}
        elif isinstance(value, list):
            value = d.to_series(value)
        args[decl["name"]] = value
    result = code["run"](*args.values())
    out = {}
    for group in result.values():
        for name, series in group.items():
            out[name] = {k: d.from_series(s) for k, s in series.items()} if isinstance(series, dict) else d.from_series(series)
    return d.flatten(out)


def ir_lags(source, checked):
    return {n.name: n.lag for n in ir.lower(source, checked).nodes if n.name and n.kind in ("stream", "panel")}


def check_program(rng, src, decls, seen, shown):
    """Returns the number of output rows compared, or None if the program
    asks for more bars than are worth making."""
    name = "random.hto"
    checked = hitherto.api._checked(src, name)
    lags = {decl["name"]: value[2] for decl, value in checked if decl["word"] == "label"}
    # What has a lag of zero or less is a feature, and has to be taken as one.
    src = re.sub(r"(?m)^label (\w+)", lambda m: ("feature " if checker.lag_at_most(lags[m[1]], 0) else "label ") + m[1], src)
    prog = hitherto.compile(src, name=name)
    for out, lag in ir_lags(name, hitherto.api._checked(src, name)).items():
        if out in lags and lag != lags[out]:
            raise SystemExit("%s\nthe IR gives `%s` the lag %s, and the checker %s" % (src, out, lag, lags[out]))
    code = {}
    exec(compile(prog.python, name, "exec"), code)

    cut = d.random_cut(rng)
    data = d.random_inputs(rng, decls, cut)
    for decl in decls:
        if decl["type_struct"][0] == "bitemporal":
            data[decl["name"]] = random_revisions(rng, decl["type_struct"][1], cut)
    lines = dict(re.findall(r"(?m)^(?:label|feature) (\w+) = (.*)$", src))
    rows = 0
    late = set()
    try:
        first = run(code, decls, data)
        for _ in range(FUTURES):
            other = d.changed_after(rng, decls, data, cut)
            for decl in decls:
                if decl["type_struct"][0] == "bitemporal":
                    other[decl["name"]] = revisions_changed_after(rng, decl["type_struct"][1], data[decl["name"]], cut)
            second = run(code, decls, other)
            for key in sorted(set(first) | set(second)):
                lag = lags[d.output_of(key)]
                if lag == checker.FUTURE:
                    continue

                def known(rows, by):
                    return [(t, v) for t, v in rows if t + by <= cut]

                a, b = first.get(key, []), second.get(key, [])
                if not d.same_stream(known(a, lag), known(b, lag), exact=True):
                    differ = sorted(set(map(repr, known(a, lag))) ^ set(map(repr, known(b, lag))))[:6]
                    raise SystemExit("%s\nTHE FUTURE LEAKED into `%s`, of lag %s, by the cut at %d:\n  %s" % (
                        src, key, text_of(lag), cut, "\n  ".join(differ)))
                rows += len(known(a, lag))
                if lag > 0 and not d.same_stream(known(a, 0), known(b, 0), exact=True):
                    late.add(d.output_of(key))
    except hto_rt.TooManyBars:
        return None
    for out, line in lines.items():
        for word in set(re.findall(r"\b[a-z_]+(?=\()", line)):
            if lags[out] != checker.FUTURE:
                seen[word] = seen.get(word, 0) + 1
                shown[word] = shown.get(word, 0) + (out in late)
    return rows


def check_a_stock_that_lists_later():
    """A stream beside a panel in `where` or `clip` gives a symbol no rows
    from before the symbol's first own row. It did until docs/57, so that a
    count over the panel at 1s knew of a stock that first came at 4s."""
    def at(*seconds):
        return d.to_stamps([s * S for s in seconds])

    a = pd.Series([1.0, 2.0, 3.0, 4.0], index=at(1, 2, 3, 4))
    old = {"A": pd.Series([5.0] * 4, index=at(1, 2, 3, 4))}
    new = dict(old, B=pd.Series([7.0], index=at(4)))
    for w in ("where(1, a, p)", "where(a, p, 0)", "where(gt(p, 0), a, a)", "where(a, a, p)", "clip(a, p, 9)",
              "clip(a, 0, p)", "clip(p, a, a)", "a + p", "gt(a, p)"):
        prog = hitherto.compile(
            "input a : Stream[bar 1s, lag 0s]\ninput p : Panel[bar 1s, lag 0s]\nlet w = %s\n"
            "feature n = across(w, present(w), count)\nfeature f = w\n" % w)
        without, with_it = (prog.run(a=a, p=p)["features"] for p in (old, new))
        assert without["n"].tolist() == [1, 1, 1, 1] and with_it["n"].tolist() == [1, 1, 1, 2], (
            w, without["n"].tolist(), with_it["n"].tolist())
        assert list(with_it["f"]["B"].index) == list(at(4)), (w, with_it["f"]["B"])


def main():
    count = int(sys.argv[1]) if len(sys.argv) > 1 else 300
    seed = int(sys.argv[2]) if len(sys.argv) > 2 else 0
    warnings.simplefilter("ignore")
    check_a_stock_that_lists_later()
    seen, shown = {}, {}
    ran = rows = 0
    for i in range(count):
        rng = random.Random("%d %d" % (seed, i))
        src, decls = random_program(rng)
        try:
            compared = check_program(rng, src, decls, seen, shown)
        except SystemExit:
            print("program %d of seed %d:" % (i, seed))
            raise
        except Exception:
            print("program %d of seed %d did not run:\n%s" % (i, seed, src))
            raise
        if compared is not None:
            ran, rows = ran + 1, rows + compared
    if count >= 300:
        blind = [w for w in OPERATORS if not shown.get(w)]
        assert not blind, "no late output with %s in it showed what it reads" % ", ".join(blind)
    print("random leaks: %d programs run on %d futures each, %d output rows known by the cut are the same in all of them; "
          "of outputs with a finite lag, %d read ahead of their stamps and were seen to, with every operator among them"
          % (ran, FUTURES, rows, shown.get("lead", 0)))


if __name__ == "__main__":
    main()
