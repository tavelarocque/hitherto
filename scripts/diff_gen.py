#!/usr/bin/env python3
"""Differential test of the code generator: htoc against hitherto/emit.py.

The two must give the same thing for every program: the same Python,
character for character, for a program that is accepted, and the same
message at the same place for one that is refused.

They are compared on every example file, on the fixed programs of
scripts/diff_emit.py when pandas is there to import it, and on random
programs from the generator in scripts/diff_check.py. About three random
programs in five are refused, most of them for a feature that reads the
future. So each one is compared a second time with every `feature`
turned into a `label`, which is allowed to look ahead. That puts the
late forms in front of both generators: a lead, a centred window, bars
stamped at their start, a forward as-of and a universe of the whole
sample.

Agreement means little for a kind of Python that never came up. So the
script keeps a list of every form the generators can write and counts
the programs each appeared in. On a run of a thousand programs or more,
a form that never appeared is a failure.

Usage, from the repo root after `dune build`:
    python3 scripts/diff_gen.py [COUNT] [SEED] [-v]
"""

import ast
import glob
import keyword
import os
import random
import re
import subprocess
import sys
import tempfile

HERE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.dirname(HERE)
HTOC = os.path.join(ROOT, "_build", "default", "bin", "htoc.exe")
sys.path.insert(0, HERE)
sys.path.insert(0, ROOT)  # for the `hitherto` package

import diff_check  # noqa: E402
from hitherto import emit as emit_ref  # noqa: E402

# Every form of Python the generators can write, as a piece of text that
# only that form produces.
FORMS = [
    "hto_rt.as_stream(", "hto_rt.as_panel(", "hto_rt.as_universe(", "bar=pd.Timedelta(",
    ".shift(freq=pd.Timedelta(", ".shift(freq=-pd.Timedelta(", "hto_rt.move(",
    ".rolling(", "center=True", "min_periods=", "hto_rt.rolling_std(", "hto_rt.rolling_count(",
    "hto_rt.paired(", ", centred=True", ", at_least=",
    "hto_rt.rolling_sum(", "hto_rt.rolling_mean(", ".min()", ".max()", ".count()", "hto_rt.first_valid", "hto_rt.last_valid",
    "hto_rt.bar(", "hto_rt.bar_panel(", 'stamp="at_start"', ", until=",
    "hto_rt.end_of_sample(", "hto_rt.later(", ", -pd.Timedelta(", "hto_rt.bar_end(", "hto_rt.latest(",
    "hto_rt.asof(", 'direction="forward"', 'hto_rt.zscore(', "hto_rt.minmax(", '"full_sample")', ".fillna(",
    "hto_rt.each(", "hto_rt.pair(", "hto_rt.beside(", "lambda s_: -s_",
    "hto_rt.across(", "hto_rt.present(", "hto_rt.top(", "hto_rt.ever(",
]  # fmt: skip
NEEDS_ALL_FORMS = 1000  # from this many random programs up, every form must have appeared

# Written by hand for what random programs seldom or never reach. Most
# of it is bars over a series whose parts reach different moments: the
# moments are put in an order, and the two generators have to agree on
# it. The last six lines are each for one thing that a planted bug
# showed the random programs could not see: the order of two moved
# reaches, a stream that only reads something made from a panel, a count
# for `top` written with leading zeros, and two moves so long that their
# sum does not fit in 64 bits.
BY_HAND = """input p : Panel[event, lag 0ms]
input q : Panel[event, lag 0ms]
input r : Panel[bar 1s, lag 0ms]
input s : Stream[event, lag 0ms]
label a = bar(shift(p, 2s) + shift(q, 1s) + p, 1s, sum)
label b = bar(bar(lead(p, 1s), 1s, sum) + bar(q, 1s, count, at_start) + shift(bar(p, 1s, sum), 1s), 2s, sum)
label c = bar(lead(shift(p, 1s), 1s) + p, 1s, sum)
label d = bar(across(bar(q, 1s, sum), present(bar(p, 1s, count)), mean) + shift(across(bar(p, 1s, sum), present(bar(p, 1s, count)), sum), 3s), 5s, max)
label e = bar(lead(q, 3s) + shift(p, 500ms) + lead(p, 3s), 1s, count, at_start)
label f = bar(bar(p, 2s, sum, at_start) + bar(p, 2s, sum) + shift(bar(q, 2s, sum), 2s), 4s, min)
label order = bar(shift(bar(p, 1s, sum), 1s) + shift(r, 2s), 2s, sum)
label reads = bar(asof(s, across(bar(p, 1s, sum), present(bar(p, 1s, count)), mean)), 2s, last)
label fills = bar(fill(bar(s, 1s, last), across(r, present(r), sum)), 2s, last)
label zeros = across(r, top(r, 0003), count)
label far = bar(shift(shift(p, 9223372036s), 9223372036s), 1s, sum)
label back = bar(lead(lead(p, 9223372036s), 9223372036s) + p, 1s, sum)
"""

# Every word Python reserves, taken from Python itself and not from
# either generator's list, with the words the generated code uses for
# itself and some names that already end in an underscore. Each is the
# name of an input, and all of them are added up.
AWKWARD_NAMES = keyword.kwlist + keyword.softkwlist + [
    "pd", "hto_rt", "run", "end", "end_", "s_", "a_", "b_", "x_", "x__", "class_", "match_"]
NAMED_BY_HAND = "".join("input %s : Stream[event, lag 0ms]\n" % name for name in AWKWARD_NAMES) + (
    "label total = %s\n" % " + ".join(AWKWARD_NAMES))


def run_htoc(path):
    p = subprocess.run([HTOC, path], capture_output=True)
    return p.stdout.decode("latin-1"), p.stderr.decode("latin-1"), p.returncode


def compare(path, label, seen):
    """True if the two agree on the program at `path`. Counts the forms
    in its Python, if it has any."""
    got = run_htoc(path)
    want = emit_ref.run(path)
    if got != want:
        with open(path, "rb") as f:
            print("DISAGREEMENT on %s" % label)
            print("source:\n%s" % f.read().decode("latin-1"))
        for name, g, w in zip(("stdout", "stderr", "exit code"), got, want):
            if g != w:
                print("--- %s from htoc:\n%s" % (name, g))
                print("--- %s from the Python generator:\n%s" % (name, w))
        return None
    if got[2] == 0:
        # What the two agree on must at least be Python.
        try:
            ast.parse(got[0])
        except SyntaxError as problem:
            print("both generators write this for %s, and it is not Python: %s" % (label, problem))
            print(got[0])
            return None
        seen["accepted"] += 1
        seen["bytes"] += len(got[0])
        for form in FORMS:
            if form in got[0]:
                seen[form] += 1
    return True


def as_labels(src):
    """The program with every feature declared as a label instead."""
    return re.sub(r"(?m)^([ \t]*)feature\b", r"\1label", src)


def fixed_programs():
    """The hand-written programs of scripts/diff_emit.py, or none where
    pandas is missing and that file cannot be imported."""
    try:
        import pandas  # noqa: F401
    except ImportError:
        return []
    import diff_emit

    return list(diff_emit.FIXED) + list(diff_emit.FIXED_PANELS)


def main():
    numbers = [a for a in sys.argv[1:] if a != "-v"]
    count = int(numbers[0]) if len(numbers) > 0 else 1000
    seed = int(numbers[1]) if len(numbers) > 1 else 0
    if not os.path.exists(HTOC):
        print("htoc is not built. Run `dune build` first.")
        return 2
    version = subprocess.run([HTOC, "--version"], capture_output=True, text=True).stdout.strip()
    if version != emit_ref.VERSION:
        print("htoc is version %s and the Python compiler says %s" % (version, emit_ref.VERSION))
        return 1

    seen = dict.fromkeys(FORMS, 0)
    seen.update(accepted=0, bytes=0)
    examples = sorted(glob.glob(os.path.join(ROOT, "examples", "*.hto")))
    for path in examples:
        if compare(path, os.path.relpath(path, ROOT), seen) is None:
            return 1

    fixed = fixed_programs()
    rng = random.Random(seed)
    compared = 0
    with tempfile.TemporaryDirectory() as tmp:
        path = os.path.join(tmp, "program.hto")

        def one(src, label):
            with open(path, "wb") as f:
                f.write(src.encode("latin-1"))
            return compare(path, label, seen)

        for text, label in ((BY_HAND, "the program written by hand in this file"),
                            (NAMED_BY_HAND, "the program of awkward names in this file")):
            before = seen["accepted"]
            if one(text, label) is None:
                return 1
            if seen["accepted"] == before:
                print("%s is refused, so it tests nothing:\n%s" % (label, emit_ref.run(path)[1]))
                return 1
        if seen["hto_rt.latest("] == 0:
            print("the program written by hand no longer makes bars run to the latest of several moments")
            return 1
        for n, src in enumerate(fixed):
            if one(src, "fixed program %d of diff_emit.py" % n) is None:
                return 1
        for i in range(count):
            src = diff_check.random_program(rng)
            for form, text in (("as written", src), ("with features as labels", as_labels(src))):
                if one(text, "random program %d %s (seed %d)" % (i, form, seed)) is None:
                    return 1
                compared += 1

    missing = [form for form in FORMS if seen[form] == 0]
    print(
        "the two generators agree on %d example files, %d fixed programs and %d random programs "
        "each compiled two ways, seed %d: %d accepted with identical Python (%d characters), "
        "%d refused with the identical message; %d of %d forms of generated code appeared"
        % (len(examples), len(fixed) + 2, count, seed, seen["accepted"], seen["bytes"],
           len(examples) + len(fixed) + 2 + compared - seen["accepted"], len(FORMS) - len(missing), len(FORMS))
    )
    if "-v" in sys.argv:
        for form in FORMS:
            print("  %6d  %s" % (seen[form], form))
    if missing and count >= NEEDS_ALL_FORMS:
        print("never written by either generator in this run, so never compared: %s" % ", ".join(missing))
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
