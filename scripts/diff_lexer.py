#!/usr/bin/env python3
"""Differential test: the real lexer against the Python reference.

Runs `htoc --tokens` and hitherto/lexer.py on every example program and
on randomly generated programs, and fails on the first disagreement in
tokens, positions, error message or exit code.

Usage, from the repo root after `dune build`:
    python3 scripts/diff_lexer.py            # 1000 random programs, seed 0
    python3 scripts/diff_lexer.py 5000 7     # 5000 random programs, seed 7
"""

import glob
import os
import random
import subprocess
import sys
import tempfile

HERE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.dirname(HERE)
HTOC = os.path.join(ROOT, "_build", "default", "bin", "htoc.exe")

sys.path.insert(0, HERE)
sys.path.insert(0, ROOT)  # for the `hitherto` package
from hitherto import lexer as lexer_ref  # noqa: E402

WORDS = [
    "input", "let", "feature", "label", "Stream", "Num", "Duration", "event", "bar", "lag",
    "Panel", "Universe", "panel", "universe", "Panels",
    "x", "y", "mid", "flow", "mid_1s", "ret_1s", "_", "_x", "x1", "barn", "lagged", "stream",
    "events", "letter", "s", "ms", "min", "ns", "us", "trailing", "centred", "last", "sum",
    "mean", "std", "at_start", "expanding", "full_sample", "forward", "shift", "lead",
    "rolling", "asof", "zscore", "INPUT", "Bar", "e5",
]
NUMBERS = ["0", "1", "2", "42", "007", "0.5", "3.14", "10.0", "1000000"]
DURATIONS = [
    "0ns", "1ns", "1us", "1ms", "1s", "1min", "5ms", "500ms", "30s", "60s", "90s", "60min",
    "9223372036s", "9223372036854775807ns", "153722867min",
]
PUNCT = list(":=,()[]+-*/")
BAD = [
    "1.5s", "0.25ms", "5sec", "3h", "10m", "1e5", "2x", "9223372037s",
    "9223372036854775808ns", "99999999999999999999999ms", "153722868min",
    "@", "$", "%", "!", "?", ";", ".", "&", "|", "<", ">", "{", "}", "~", "^", '"', "'", "\\",
]
SEPARATORS = [" ", " ", " ", "  ", "\t", "\n", "\n", "\r\n", " # a comment\n", "#x=1s\n", ""]


def random_program(rng):
    """Half the programs are clean: valid tokens that never touch each other.
    The other half are adversarial: tokens may run together and a few are
    invalid, so the two lexers must also agree on where the first error is."""
    clean = rng.random() < 0.5
    separators = [s for s in SEPARATORS if s] if clean else SEPARATORS
    pieces = []
    for _ in range(rng.randint(0, 60)):
        roll = rng.random()
        if roll < 0.40:
            pieces.append(rng.choice(WORDS))
        elif roll < 0.55:
            pieces.append(rng.choice(NUMBERS))
        elif roll < 0.70:
            pieces.append(rng.choice(DURATIONS))
        elif clean or roll < 0.97:
            pieces.append(rng.choice(PUNCT))
        else:
            pieces.append(rng.choice(BAD))
        pieces.append(rng.choice(separators))
    return "".join(pieces)


def run_htoc(path):
    p = subprocess.run([HTOC, "--tokens", path], capture_output=True)
    return p.stdout.decode("latin-1"), p.stderr.decode("latin-1"), p.returncode


def compare(path, label):
    got = run_htoc(path)
    want = lexer_ref.run(path)
    if got != want:
        with open(path, "rb") as f:
            src = f.read()
        print("DISAGREEMENT on %s" % label)
        print("source: %r" % src)
        for name, g, w in zip(("stdout", "stderr", "exit code"), got, want):
            if g != w:
                print("--- %s from htoc:\n%s" % (name, g))
                print("--- %s from the reference:\n%s" % (name, w))
        return False
    return True


def main():
    count = int(sys.argv[1]) if len(sys.argv) > 1 else 1000
    seed = int(sys.argv[2]) if len(sys.argv) > 2 else 0
    if not os.path.exists(HTOC):
        print("htoc is not built. Run `dune build` first.")
        return 2

    examples = sorted(glob.glob(os.path.join(ROOT, "examples", "*.hto")))
    for path in examples:
        if not compare(path, os.path.relpath(path, ROOT)):
            return 1

    rng = random.Random(seed)
    errors_seen = 0
    with tempfile.TemporaryDirectory() as tmp:
        path = os.path.join(tmp, "random.hto")
        for i in range(count):
            src = random_program(rng)
            with open(path, "wb") as f:
                f.write(src.encode("latin-1"))
            if lexer_ref.run(path)[2] != 0:
                errors_seen += 1
            if not compare(path, "random program %d (seed %d)" % (i, seed)):
                return 1

    print(
        "lexer agrees with the reference on %d example files and %d random programs "
        "(%d of them invalid), seed %d" % (len(examples), count, errors_seen, seed)
    )
    return 0


if __name__ == "__main__":
    sys.exit(main())
