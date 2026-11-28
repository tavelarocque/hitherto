#!/usr/bin/env python3
"""Exercise: is `diff` finished?

`diff(s, d)` is meant to be the change in a stream over the last d:

    diff(s, d)  =  s - shift(s, d)

This script fails until `diff` is built. It never says what the lag rule
is. It checks the work against the definition above instead: a program
that uses `diff` must get exactly the type, and exactly the error, that
the same program gets with the definition written out by hand.

docs/exercise-diff.md walks through the steps.

Usage, from the repo root after `dune build`:
    python3 scripts/exercise_diff.py           # pass or fail for each part
    python3 scripts/exercise_diff.py --show    # also show both outputs where they differ
"""

import ast
import glob
import os
import re
import subprocess
import sys
import tempfile

HERE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.dirname(HERE)
HTOC = os.path.join(ROOT, "_build", "default", "bin", "htoc.exe")

sys.path.insert(0, HERE)
sys.path.insert(0, ROOT)  # for the `hitherto` package
from hitherto import checker as check_ref  # noqa: E402

PRELUDE = """\
input x : Stream[event, lag 0ms]
input early : Stream[event, lag -2s]
input slow : Stream[event, lag 5ms]
input bars : Stream[bar 1s, lag 0ms]
input late : Stream[bar 1s, lag 5ms]
input k : Num
input unknown : Duration
let ahead = lead(x, 5s)
let smooth = rolling(bars, 10s, centred, mean)
let whole = zscore(x, full_sample)
let far = lead(slow, 9223372036s)
let w = 30s
"""
FIRST_LINE = PRELUDE.count("\n") + 1  # the line the test declaration is on

EVENT_STREAMS = ["x", "early", "slow", "ahead", "whole", "far"]
BAR_STREAMS = ["bars", "late", "smooth"]
EVENT_AMOUNTS = ["0s", "1ns", "5ms", "1s", "5min", "9223372036s", "w"]
BAR_AMOUNTS = ["0s", "1s", "5s", "1min", "w"]

# Each form is one declaration with {D} standing for the diff of a stream.
FORMS = [
    "let a = {D}",
    "feature f = {D}",
    "label y = {D}",
    "feature f = shift({D}, 5min)",
    "let a = {D} * k + {S}",
    "let a : Stream[{G}, lag 0ms] = {D}",
]


def run_htoc(src, tmp):
    path = os.path.join(tmp, "t.hto")
    with open(path, "wb") as f:
        f.write(src.encode("latin-1"))
    p = subprocess.run([HTOC, "--check", path], capture_output=True)
    strip = lambda b: b.decode("latin-1").replace(path, "t.hto")  # noqa: E731
    return strip(p.stdout), strip(p.stderr), p.returncode


def run_reference(src, tmp):
    path = os.path.join(tmp, "t.hto")
    with open(path, "wb") as f:
        f.write(src.encode("latin-1"))
    out, err, code = check_ref.run(path)
    return out, err.replace(path, "t.hto"), code


def pairs():
    """Programs that use diff, each with the same program written out by hand."""
    for streams, amounts, grid in (
        (EVENT_STREAMS, EVENT_AMOUNTS, "event"),
        (BAR_STREAMS, BAR_AMOUNTS, "bar 1s"),
    ):
        for s in streams:
            for d in amounts:
                short = "diff(%s, %s)" % (s, d)
                written_out = "(%s - shift(%s, %s))" % (s, s, d)
                for form in FORMS:
                    yield (
                        PRELUDE + form.format(D=short, S=s, G=grid) + "\n",
                        PRELUDE + form.format(D=written_out, S=s, G=grid) + "\n",
                    )
    # A diff of a diff, and a diff as the stream of a shift.
    for s, d in (("x", "1s"), ("ahead", "5s"), ("late", "1s"), ("smooth", "5s")):
        once = "(%s - shift(%s, %s))" % (s, s, d)
        yield (
            PRELUDE + "feature f = diff(diff(%s, %s), %s)\n" % (s, d, d),
            PRELUDE + "feature f = (%s - shift(%s, %s))\n" % (once, once, d),
        )


# Wrong uses, and the exact message each must get. The wording follows
# `shift`, and each points at the argument that is wrong.
MISTAKES = [
    ("let a = diff(x)", "9: error: `diff` takes 2 arguments (a stream and a duration), but got 1"),
    ("let a = diff(x, 1s, 1s)", "9: error: `diff` takes 2 arguments (a stream and a duration), but got 3"),
    ("let a = diff(k, 1s)", "14: error: the first argument of `diff` must be a stream, but this is a Num"),
    ("let a = diff(w, 1s)", "14: error: the first argument of `diff` must be a stream, but this is a Duration"),
    ("let a = diff(x, k)", "17: error: the second argument of `diff` must be a duration, but this is a Num"),
    ("let a = diff(x, bars)", "17: error: the second argument of `diff` must be a duration, but this is a stream"),
    (
        "let a = diff(x, unknown)",
        "17: error: the amount in `diff` must be known when the program is compiled, such as `5s`",
    ),
    (
        "let a = diff(late, 5ms)",
        "20: error: on grid `bar 1s`, the amount in `diff` must be a whole number of bars, but 5ms is not",
    ),
    ("let a = diff(nope, also_nope)", "14: error: unknown name `nope`"),
    ("let a = diff(k, also_nope)", "17: error: unknown name `also_nope`"),
    ("let a = (diff(x))", "9: error: `diff` takes 2 arguments (a stream and a duration), but got 1"),
]


def show(label, result):
    out, err, code = result
    print("    %s: exit code %d" % (label, code))
    for line in (out + err).rstrip("\n").split("\n")[-4:]:
        print("      " + line)


def part_definition(tmp, verbose):
    """diff behaves exactly like its definition written out."""
    total = 0
    for short, written_out in pairs():
        total += 1
        got = run_htoc(short, tmp)
        want = run_htoc(written_out, tmp)
        if got != want:
            print("  FAIL on this declaration (after the fixed inputs at the top of the script):")
            print("    " + short[len(PRELUDE):].strip())
            print("  It must behave exactly like:")
            print("    " + written_out[len(PRELUDE):].strip())
            if verbose:
                show("with diff", got)
                show("written out", want)
            else:
                show("with diff", got)
                print("    run with --show to see what the written-out form gives")
            return False
    print("  %d programs agree with the definition written out" % total)
    return True


def part_mistakes(tmp, verbose):
    """Wrong uses get the right message at the right place."""
    for decl, tail in MISTAKES:
        got = run_htoc(PRELUDE + decl + "\n", tmp)
        want = ("", "t.hto:%d:%s\n" % (FIRST_LINE, tail), 1)
        if got != want:
            print("  FAIL on: " + decl)
            print("    expected: " + want[1].strip())
            show("got", got)
            return False
    print("  %d wrong uses are reported correctly" % len(MISTAKES))
    return True


def part_reference(tmp, verbose):
    """The Python reference checker agrees with htoc on programs that use diff."""
    programs = [short for short, _ in pairs()] + [PRELUDE + d + "\n" for d, _ in MISTAKES]
    for src in programs:
        got = run_htoc(src, tmp)
        want = run_reference(src, tmp)
        if "unknown function `diff`" in want[1]:
            print("  FAIL: hitherto/checker.py does not know diff yet")
            return False
        if got != want:
            print("  FAIL: htoc and hitherto/checker.py disagree on:")
            print("    " + src[len(PRELUDE):].strip())
            show("htoc", got)
            show("checker.py", want)
            return False
    print("  the reference checker agrees on %d programs" % len(programs))
    return True


def part_tests(tmp, verbose):
    """There is an expect test, a generator entry and a planted bug for diff."""
    ok = True
    tests = "".join(open(p, encoding="utf-8").read() for p in glob.glob(os.path.join(ROOT, "test", "*.ml")))
    if "diff(" not in tests:
        print("  FAIL: no expect test in test/ uses diff(")
        ok = False
    generator = open(os.path.join(HERE, "diff_check.py"), encoding="utf-8").read()
    if '"diff"' not in generator and "diff(" not in generator:
        print("  FAIL: scripts/diff_check.py never generates a diff")
        ok = False
    tree = ast.parse(open(os.path.join(HERE, "planted_bugs.py"), encoding="utf-8").read())
    bugs = []
    for node in tree.body:
        if isinstance(node, ast.Assign) and getattr(node.targets[0], "id", "") == "BUGS":
            bugs = ast.literal_eval(node.value)
    if not any(re.search(r"\bdiff\b", description.lower()) for description, _, _, _ in bugs):
        print("  FAIL: scripts/planted_bugs.py has no bug whose description mentions diff")
        ok = False
    if ok:
        print("  an expect test, a generator entry and a planted bug are all there")
    return ok


PARTS = [
    ("1. the checker: diff matches its definition", part_definition),
    ("2. the checker: wrong uses of diff", part_mistakes),
    ("3. the reference checker agrees", part_reference),
    ("4. tests, generator and planted bug", part_tests),
]


def main():
    verbose = "--show" in sys.argv[1:]
    if not os.path.exists(HTOC):
        print("htoc is not built. Run `dune build` first.")
        return 2
    passed = 0
    with tempfile.TemporaryDirectory() as tmp:
        for title, part in PARTS:
            print(title)
            if part(tmp, verbose):
                passed += 1
    print()
    if passed == len(PARTS):
        print("all %d parts pass: diff is finished" % len(PARTS))
        return 0
    print("%d of %d parts pass" % (passed, len(PARTS)))
    return 1


if __name__ == "__main__":
    sys.exit(main())
