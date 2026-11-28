#!/usr/bin/env python3
"""Differential test: the real parser against the Python reference.

For the example programs and for randomly generated programs it checks:

  1. `htoc --parse` and `htoc --ast` against hitherto/parser.py. Any
     difference in printed program, tree shape, source spans, error
     message or exit code is a failure.
  2. The round trip. A valid program is printed, the printed text is
     parsed again, and the two trees must have the same shape. This is
     what catches a printer that drops parentheses the tree needs.

Usage, from the repo root after `dune build`:
    python3 scripts/diff_parser.py            # 1000 random programs, seed 0
    python3 scripts/diff_parser.py 5000 7     # 5000 random programs, seed 7
"""

import glob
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
from hitherto import parser as parser_ref  # noqa: E402

NAMES = ["x", "y", "mid", "flow", "mid_1s", "_x", "a1", "barn", "lagged", "stream", "s", "ms"]
FUNCTIONS = ["bar", "shift", "lead", "rolling", "asof", "zscore", "f"]
MODES = ["trailing", "centred", "last", "sum", "mean", "std", "at_start", "expanding",
         "full_sample", "forward"]
NUMBERS = ["0", "1", "2", "42", "007", "0.5", "3.14"]
DURATIONS = ["0ns", "0ms", "1ns", "250us", "1ms", "5ms", "500ms", "1500ms", "1s", "30s",
             "60s", "90s", "1min", "60min", "9223372036s"]
# Pieces used only to break programs.
STRAY = ["input", "let", "feature", "label", "Stream", "Panel", "Universe", "Num", "Duration", "event", "bar",
         "lag", ":", "=", ",", "(", ")", "[", "]", "+", "-", "*", "/", "x", "1", "0.5",
         "1s", "5ms", "1.5s", "5sec", "@", "$", "9223372037s"]
GAPS = [" ", " ", " ", "  ", "\t", "\n", "\r\n", " # note\n"]
SPAN = re.compile(r"\d+:\d+-\d+:\d+")


def random_type(rng):
    roll = rng.random()
    if roll < 0.15:
        return ["Num"]
    if roll < 0.30:
        return ["Duration"]
    grid = ["event"] if rng.random() < 0.5 else ["bar", rng.choice(DURATIONS)]
    sign = rng.choice([[], [], ["+"], ["-"]])
    word = rng.choice(["Stream", "Stream", "Panel", "Universe"])
    return [word, "["] + grid + [",", "lag"] + sign + [rng.choice(DURATIONS), "]"]


def random_expr(rng, depth):
    """A random token list derived from the expression grammar. Parentheses
    appear only where this function chooses to put them, so the tree a
    token list parses to is decided by precedence, not by the generator."""
    roll = rng.random()
    if depth <= 0 or roll < 0.30:
        kind = rng.random()
        if kind < 0.5:
            return [rng.choice(NAMES + MODES)]
        if kind < 0.75:
            return [rng.choice(NUMBERS)]
        return [rng.choice(DURATIONS)]
    if roll < 0.60:
        op = rng.choice(["+", "-", "*", "/"])
        return random_expr(rng, depth - 1) + [op] + random_expr(rng, depth - 1)
    if roll < 0.70:
        return ["-"] + random_expr(rng, depth - 1)
    if roll < 0.82:
        return ["("] + random_expr(rng, depth - 1) + [")"]
    tokens = [rng.choice(FUNCTIONS), "("]
    for i in range(rng.randint(0, 3)):
        if i:
            tokens.append(",")
        tokens += random_expr(rng, depth - 1)
    return tokens + [")"]


def random_decl(rng):
    roll = rng.random()
    name = rng.choice(NAMES)
    if roll < 0.25:
        return ["input", name, ":"] + random_type(rng)
    body = random_expr(rng, rng.randint(0, 4))
    if roll < 0.55:
        annotation = [":"] + random_type(rng) if rng.random() < 0.25 else []
        return ["let", name] + annotation + ["="] + body
    return [rng.choice(["feature", "label"]), name, "="] + body


def random_tokens(rng):
    tokens = []
    for _ in range(rng.randint(0, 6)):
        tokens += random_decl(rng)
    return tokens


def break_tokens(rng, tokens):
    """Damage a valid token list in one to three places."""
    tokens = list(tokens)
    for _ in range(rng.randint(1, 3)):
        roll = rng.random()
        at = rng.randrange(len(tokens) + 1)
        if roll < 0.30 and tokens:
            del tokens[min(at, len(tokens) - 1)]
        elif roll < 0.60:
            tokens.insert(at, rng.choice(STRAY))
        elif roll < 0.80 and tokens:
            tokens[min(at, len(tokens) - 1)] = rng.choice(STRAY)
        elif roll < 0.90 and len(tokens) > 1:
            i = rng.randrange(len(tokens) - 1)
            tokens[i], tokens[i + 1] = tokens[i + 1], tokens[i]
        else:
            tokens = tokens[:at]
    return tokens


def render(rng, tokens, tight):
    """Join tokens with random whitespace. With tight, some gaps are empty,
    so neighbouring tokens may run together."""
    out = [rng.choice(["", "", "\n", "# header\n", "  "])]
    for t in tokens:
        out.append(t)
        out.append("" if tight and rng.random() < 0.25 else rng.choice(GAPS))
    return "".join(out)


def random_program(rng):
    tokens = random_tokens(rng)
    roll = rng.random()
    if roll < 0.50:
        return render(rng, tokens, tight=False)
    if roll < 0.62:
        return render(rng, tokens, tight=True)
    return render(rng, break_tokens(rng, tokens), tight=rng.random() < 0.3)


def run_htoc(flag, path):
    p = subprocess.run([HTOC, flag, path], capture_output=True)
    return p.stdout.decode("latin-1"), p.stderr.decode("latin-1"), p.returncode


def show_source(path):
    with open(path, "rb") as f:
        print("source: %r" % f.read())


def compare(path, label):
    """Check 1: htoc against the reference, for both output modes."""
    for flag, mode in (("--parse", "parse"), ("--ast", "ast")):
        got = run_htoc(flag, path)
        want = parser_ref.run(path, mode)
        if got != want:
            print("DISAGREEMENT on %s with %s" % (label, flag))
            show_source(path)
            for name, g, w in zip(("stdout", "stderr", "exit code"), got, want):
                if g != w:
                    print("--- %s from htoc:\n%s" % (name, g))
                    print("--- %s from the reference:\n%s" % (name, w))
            return False
    return True


def round_trip(path, scratch, label):
    """Check 2: print, parse the printed text, and compare tree shapes."""
    printed, _, code = run_htoc("--parse", path)
    if code != 0:
        return True  # an invalid program has no tree to round-trip
    with open(scratch, "wb") as f:
        f.write(printed.encode("latin-1"))
    again, _, code_again = run_htoc("--parse", scratch)
    tree_before = SPAN.sub("", run_htoc("--ast", path)[0])
    tree_after = SPAN.sub("", run_htoc("--ast", scratch)[0])
    if code_again != 0 or again != printed or tree_before != tree_after:
        print("ROUND TRIP FAILED on %s" % label)
        show_source(path)
        print("--- printed:\n%s" % printed)
        print("--- printed again (exit %d):\n%s" % (code_again, again))
        print("--- tree before:\n%s" % tree_before)
        print("--- tree after:\n%s" % tree_after)
        return False
    return True


def main():
    count = int(sys.argv[1]) if len(sys.argv) > 1 else 1000
    seed = int(sys.argv[2]) if len(sys.argv) > 2 else 0
    if not os.path.exists(HTOC):
        print("htoc is not built. Run `dune build` first.")
        return 2

    with tempfile.TemporaryDirectory() as tmp:
        scratch = os.path.join(tmp, "printed.hto")

        examples = sorted(glob.glob(os.path.join(ROOT, "examples", "*.hto")))
        for path in examples:
            label = os.path.relpath(path, ROOT)
            if not compare(path, label) or not round_trip(path, scratch, label):
                return 1

        rng = random.Random(seed)
        invalid = 0
        path = os.path.join(tmp, "random.hto")
        for i in range(count):
            src = random_program(rng)
            with open(path, "wb") as f:
                f.write(src.encode("latin-1"))
            label = "random program %d (seed %d)" % (i, seed)
            if parser_ref.run(path, "parse")[2] != 0:
                invalid += 1
            if not compare(path, label) or not round_trip(path, scratch, label):
                return 1

    print(
        "parser agrees with the reference on %d example files and %d random programs "
        "(%d of them invalid), seed %d; every valid one survives a print and re-parse"
        % (len(examples), count, invalid, seed)
    )
    return 0


if __name__ == "__main__":
    sys.exit(main())
