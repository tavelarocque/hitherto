#!/usr/bin/env python3
"""Tests of the generated Python: does it compute the right values, and
does it keep the promise the type checker made?

For each random program that type checks, this script makes random data
for its inputs and then asks two questions.

1. Values. The program is compiled with `htoc` and the Python is run on
   the data. The same program is run by scripts/eval_ref.py, an
   interpreter in plain Python written from the definitions. Every
   feature and label must have the same rows and the same values.

2. Non-interference. A cut time T is picked. A second data set is made
   that is identical in every input row available by T (timestamp plus
   declared lag at or before T) and different after it: values changed,
   rows removed, rows added. The generated Python is run on both. For an
   output with lag L, every row with timestamp plus L at or before T
   must be exactly the same in the two runs. This is the statement
   proved on paper in docs/06-lag-rules.md, tested on the code that runs.

The same run also tests the test. An output with a lag above zero
really does read ahead, so if it were passed off as a feature the
comparison should fail. The script makes that comparison too, for every
such output, and counts how often the difference shows. If it never
showed, the leak detector would be blind.

To see more values, every plain `let` of a stream is turned into a
`label` first, so it is returned and compared too.

Before any of that, the hand-written runtime module is checked on its
own: what it accepts as an input stream and what it refuses.

Needs pandas. Usage, from the repo root after `dune build`:
    python3 scripts/diff_emit.py            # 300 programs, seed 0
    python3 scripts/diff_emit.py 1000 7     # 1000 programs, seed 7
"""

import math
import os
import random
import re
import subprocess
import sys
import tempfile
import warnings

HERE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.dirname(HERE)
HTOC = os.path.join(ROOT, "_build", "default", "bin", "htoc.exe")

sys.path.insert(0, HERE)
sys.path.insert(0, ROOT)  # for the `hitherto` package
sys.path.insert(0, os.path.join(ROOT, "runtime"))
from hitherto import checker as check_ref  # noqa: E402
import diff_check  # noqa: E402
import eval_ref  # noqa: E402

try:
    import pandas as pd
except ImportError:
    print("pandas is not installed, and the generated code needs it: python3 -m pip install pandas")
    sys.exit(2)

import hto_rt  # noqa: E402

# A random program can ask for one-nanosecond bars over twenty minutes.
# The runtime refuses that above a limit, and the limit is set low here
# so that such programs are turned away quickly and skipped.
hto_rt.MAX_BARS = 20_000

# All data sits in one twenty-minute stretch. The start is a whole
# multiple of every bar width the generator uses.
BASE = 1_767_623_400 * 10**9  # 2026-01-05 14:30:00 UTC, in nanoseconds
SPAN = 1200 * 10**9
UNIT_NS = diff_check.UNIT_NS
TOO_MANY_ROWS = 600  # the reference interpreter is quadratic, so long streams are skipped
TRIES_FOR_FIXED = 400  # data sets a fixed program may be given before one is short enough


def lag_from_text(text):
    """`5s`, `-995ms` or `future`, as written in a type, to nanoseconds or None."""
    if text == "future":
        return None
    sign = -1 if text.startswith("-") else 1
    number, unit = re.fullmatch(r"-?(\d+)(ns|us|ms|s|min)", text).groups()
    return sign * int(number) * UNIT_NS[unit]


# --- programs ---

# Hand-written programs that the random generator would not think of:
# names Python reserves, numbers Python would not accept as written,
# a duration passed along through several names, every aggregation in
# both window modes and in bars stamped at either end, windows a few
# nanoseconds long, where half a window is half a nanosecond, both
# directions of asof, both modes of zscore, fill with a number and with
# a second stream, and every aggregation with a minimum count.
FIXED = [
    """input class : Stream[event, lag 0ms]
input class_ : Stream[event, lag 0ms]
input pd : Stream[bar 1s, lag 0ms]
input True : Num
label lambda = class + class_
label run = pd * True
label hto_rt = run
label x_ = lambda
feature import = shift(x_, 1s)
label sum = hto_rt
""",
    """input a : Stream[event, lag 0ms]
let k = 007
let z = 000
let h = 1.50
let q = 00.5
label c = a * k + z - h / q + 10
label d = - -a / (k - 6)
""",
    """input a : Stream[event, lag 0ms]
let w = 2s
let v = w
let u : Duration = v
label c = shift(a, v)
label d = rolling(a, u, trailing, sum)
feature f = shift(a, w)
""",
] + [
    """input a : Stream[event, lag 0ms]
input b : Stream[bar 1s, lag 0ms]
label t_a = rolling(a, 3s, trailing, %(how)s)
label c_a = rolling(a, 3s, centred, %(how)s)
label t_b = rolling(b, 3s, trailing, %(how)s)
label c_b = rolling(b, 3s, centred, %(how)s)
label c_b2 = rolling(b, 2s, centred, %(how)s)
label ns_3 = rolling(a, 3ns, centred, %(how)s)
label ns_1 = rolling(a, 1ns, trailing, %(how)s)
feature f = rolling(shift(a, 2s), 3s, centred, %(how)s)
""" % {"how": how}
    for how in ("sum", "mean", "std", "min", "max", "count", "first", "last")
] + [
    """input a : Stream[event, lag 0ms]
input b : Stream[bar 1s, lag 0ms]
label end_a = bar(a, 2s, %(how)s)
label start_a = bar(a, 2s, %(how)s, at_start)
label end_b = bar(b, 5s, %(how)s, at_end)
label start_b = bar(b, 5s, %(how)s, at_start)
label odd = bar(a, 7s, %(how)s)
label twice = bar(bar(a, 1s, %(how)s), 3s, %(how)s)
feature f = bar(a, 2s, %(how)s)
feature g = shift(start_a, 2s)
""" % {"how": how}
    for how in ("sum", "mean", "std", "min", "max", "count", "first", "last")
] + [
    """input a : Stream[event, lag 0ms]
input b : Stream[bar 1s, lag 0ms]
input late : Stream[event, lag 5ms]
label ab = asof(a, b)
label ba = asof(b, a, backward)
label fwd_ab = asof(a, b, forward)
label fwd_ba = asof(b, a, forward)
label self = asof(a, a)
label late_at_a = asof(a, late)
feature f = asof(b, a) * b
feature g = shift(asof(a, late), 5ms)
""",
    """input a : Stream[event, lag 0ms]
input b : Stream[bar 1s, lag 0ms]
label za = zscore(a, expanding)
label zb = zscore(b, expanding)
label whole_a = zscore(a, full_sample)
label whole_b = zscore(b, full_sample)
feature f = zscore(rolling(a, 3s, trailing, mean), expanding)
label z_of_bars = zscore(bar(a, 1s, sum), expanding)
""",
    """input a : Stream[event, lag 0ms]
input b : Stream[bar 1s, lag 0ms]
feature ma = minmax(a, expanding)
feature mb = minmax(b, expanding)
label whole_a = minmax(a, full_sample)
label whole_b = minmax(b, full_sample)
feature f = minmax(rolling(a, 3s, trailing, mean), expanding) - minmax(a, expanding)
label of_bars = minmax(bar(a, 1s, sum), full_sample)
feature twice = minmax(minmax(a, expanding), expanding)
""",
    """input a : Stream[event, lag 0ms]
input b : Stream[bar 1s, lag 0ms]
label bars = fill(bar(a, 1s, sum), 0)
label means = fill(bar(a, 1s, mean), -1 / 2)
feature spread = fill(rolling(b, 3s, trailing, std), 0)
feature ratio = fill(b / shift(b, 1s) - 1, 0)
feature both = fill(b + asof(b, a), 7) * 2
label ahead = fill(lead(b, 2s) - b, 0.25)
feature nested = fill(fill(shift(b, 1s) / b, 1), 2)
feature after = rolling(fill(bar(a, 1s, sum), 0), 3s, trailing, sum)
label inside = bar(fill(a, 0), 1s, count)
""",
    """input a : Stream[event, lag 0ms]
input b : Stream[bar 1s, lag 0ms]
input c : Stream[bar 1s, lag 0ms]
label bc = fill(b, c)
label cb = fill(c, b)
label self = fill(b, b)
feature back = fill(b, shift(b, 1s))
feature slow = fill(rolling(b, 2s, trailing, mean, 2), rolling(b, 5s, trailing, mean, 2))
label ahead = fill(b, lead(c, 2s))
feature twice = fill(fill(b, c), 0)
feature events = fill(a, shift(a, 1s))
feature spread = fill(rolling(b, 3s, trailing, std, 3), rolling(c, 3s, trailing, std, 2))
label mixed = fill(b * 2, c) - fill(c, 1)
""",
] + [
    """input a : Stream[event, lag 0ms]
input b : Stream[bar 1s, lag 0ms]
label t1 = rolling(a, 3s, trailing, %(how)s, 1)
label t2 = rolling(a, 3s, trailing, %(how)s, 2)
label t4 = rolling(a, 3s, trailing, %(how)s, 4)
label c2 = rolling(a, 3s, centred, %(how)s, 2)
label b2 = rolling(b, 3s, trailing, %(how)s, 2)
label b3 = rolling(b, 4s, centred, %(how)s, 3)
label never = rolling(b, 5s, trailing, %(how)s, 999999999)
feature f = rolling(shift(b, 2s), 3s, centred, %(how)s, 2)
feature g = rolling(fill(b, 0), 3s, trailing, %(how)s, 3)
""" % {"how": how}
    for how in ("sum", "mean", "std", "min", "max", "count", "first", "last")
]

# Two series over a window, in every aggregation: events and bars, both
# modes, a series with itself, with one side moved, and minimum counts.
FIXED += [
    """input a : Stream[event, lag 0ms]
input b : Stream[event, lag 0ms]
input c : Stream[bar 1s, lag 0ms]
input d : Stream[bar 1s, lag 0ms]
label ab = paired(a, b, 3s, trailing, %(how)s)
label self = paired(a, a, 3s, trailing, %(how)s)
label cd = paired(c, d, 3s, trailing, %(how)s)
label centred = paired(c, d, 4s, centred, %(how)s)
label events = paired(a, b, 3s, centred, %(how)s, 3)
feature back = paired(d, shift(c, 1s), 5s, trailing, %(how)s, 4)
feature f = paired(shift(c, 2s), shift(d, 1s), 3s, centred, %(how)s)
label wide = paired(c * 2, fill(d, 0), 60s, trailing, %(how)s, 999999999)
label ahead = paired(lead(c, 1s), d, 2s, trailing, %(how)s)
feature nested = paired(paired(c, d, 3s, trailing, %(how)s), c, 4s, trailing, %(how)s)
""" % {"how": how}
    for how in ("cov", "corr", "beta")
]

# The leak of docs/53. Until then a stream's bars ran to its own last row,
# so an empty bar existed only if the stream traded again, and `asof` on
# another stream's clock read a stale count where it would not. With the
# second stream's rows the clock, every bar shape is read across streams.
# Random data seldom leaves a whole bar empty just before the cut, since
# rows crowd there, so `check_a_stream_that_stops` runs this program on
# two days written by hand as well. Here it holds the two compilers to
# each other on the new rule.
STREAMS_THAT_STOP = """input s : Stream[event, lag 0ms]
input c : Stream[event, lag 0ms]
input g : Stream[bar 1s, lag 0ms]
feature stale = asof(c, bar(s, 1s, count))
feature filled = fill(asof(g, bar(s, 1s, sum)), 0)
feature moved = asof(c, bar(shift(s, 2s), 1s, count))
feature gone = asof(c, shift(bar(lead(s, 3s), 1s, count), 3s))
feature both = bar(s, 1s, count) + bar(c, 1s, count)
label ahead = asof(c, bar(lead(s, 5s), 1s, count))
"""
FIXED.append(STREAMS_THAT_STOP)

# The example programs that type check are run as well.
for _name in ("pipeline.hto", "pipeline_carry.hto", "pipeline_fill.hto", "pipeline_enough.hto"):
    with open(os.path.join(ROOT, "examples", _name), encoding="utf-8") as _f:
        FIXED.append(_f.read())


# Programs with many stocks in them, written by hand so that every
# function meets a panel in every position it can, whatever the random
# programs happen to draw.
FIXED_PANELS = [
    """input p : Panel[event, lag 0ms]
feature a = shift(p, 1s)
feature b = rolling(p, 5s, trailing, mean)
label c = lead(p, 2s)
feature d = -p * 2 + 1
feature e = zscore(p, expanding)
feature g = fill(p, 0)
label h = rolling(p, 4s, centred, sum, 2)
label i = zscore(p, full_sample)
feature m = minmax(p, expanding)
label n = minmax(p, full_sample)
feature j = rolling(p, 3s, trailing, std)
feature k = rolling(p, 3s, trailing, count, 2)
""",
    """input p : Panel[event, lag 0ms]
feature n = bar(p, 1s, count)
feature l = bar(p, 1s, last)
label s = bar(p, 2s, sum, at_start)
feature r = bar(bar(p, 1s, sum), 5s, mean)
feature m = bar(shift(p, 1s), 1s, max)
label q = bar(lead(p, 3s), 1s, count)
label t = bar(bar(p, 1s, sum, at_start), 2s, count)
label u = bar(bar(p, 1s, count, at_start), 3s, sum)
""",
    """input p : Panel[event, lag 0ms]
input q : Panel[event, lag 0ms]
feature a = p + q
feature b = asof(p, q)
label c = asof(p, q, forward)
feature d = fill(p, q)
feature e = p / q
feature f = bar(p + q, 1s, count)
""",
    """input p : Panel[event, lag 0ms]
input x : Stream[event, lag 0ms]
feature a = p - x
feature b = x * p
feature c = asof(x, p)
feature d = asof(p, x)
feature e = fill(p, x)
feature f = fill(x, p)
feature g = bar(x + p, 1s, count)
feature h = fill(asof(x, p), 0)
""",
    """input p : Panel[bar 1s, lag 0ms]
input u : Universe[bar 1s, lag 0ms]
feature a = across(p, u, rank)
feature b = across(p, u, demean)
feature c = across(p, u, zscore)
feature d = across(p, u, mean)
feature e = across(p, u, sum)
feature f = across(p, u, count)
""",
    """input p : Panel[event, lag 0ms]
let b = bar(p, 1s, last)
let n = bar(p, 1s, count)
feature a = across(b, present(b), rank)
feature c = across(n, present(n), count)
feature d = across(b, top(b, 2), demean)
feature e = across(b, top(n, 1), mean)
feature t = across(n, top(n, 2), rank)
label f = across(b, ever(b), zscore)
label g = across(b, ever(b), count)
label h = across(n, shift(ever(n), 5s), sum)
feature u = shift(across(n, present(n), count), 1s) - across(b, present(b), sum)
feature v = fill(b, across(n, present(n), count))
""",
    """input p : Panel[bar 1s, lag 0ms]
input u : Universe[bar 1s, lag 2s]
feature a = across(p, shift(u, 2s), sum)
label b = across(p, u, rank)
label c = across(p, lead(u, 1s), mean)
feature d = across(shift(p, 1s), shift(u, 3s), demean)
feature e = across(p, shift(u, 5s), count)
""",
    """input p : Panel[event, lag 0ms]
let b = bar(p, 1s, last)
let m = across(b, present(b), mean)
feature rel = b - m
feature filled = fill(b, m)
feature smooth = rolling(across(b, present(b), demean), 5s, trailing, sum)
feature wide = across(fill(b, m), present(fill(b, 0)), count)
""",
    """input p : Panel[bar 1s, lag 1s]
input q : Panel[bar 1s, lag 0ms]
feature a = shift(p, 1s) + q
label b = p * q
feature c = across(shift(p, 1s), present(q), rank)
feature d = across(q, present(shift(p, 1s)), count)
label e = across(p, top(q, 2), zscore)
""",
    """input p : Panel[event, lag 0ms]
input k : Num
feature a = p * k
feature b = k - p
feature c = fill(p, k)
feature d = (p + k) / (k + 1)
""",
    """input p : Panel[event, lag 0ms]
input s : Num
input a : Stream[event, lag 0ms]
input b : Num
feature f = p * s
feature g = a + p * s - b
feature h = fill(p, s) / b
""",
    """input p : Panel[bar 1s, lag 0ms]
let busy = top(rolling(p, 3s, trailing, sum), 2)
feature a = across(p, busy, rank)
feature b = across(p, shift(busy, 1s), demean)
feature c = across(rolling(p, 2s, trailing, mean), present(p), zscore)
label d = across(p, present(lead(p, 1s)), count)
label e = across(p, top(rolling(p, 4s, centred, mean), 1), sum)
""",
    # Bars over a series whose parts reach different moments, so that the
    # bars have to run to the latest of several. No random program in
    # three seeds of 300 wrote one, which scripts/diff_gen.py found by
    # counting the forms of generated code that came up. And `reads`: a
    # plain stream that looks something up in a stream made from a
    # panel. Its rows are its own, so its bars stop at its own last row.
    # And `scaled`: a stream made from a panel and then put through
    # `minmax`, which is still made from the panel, so its bars run to
    # the panel's bound.
    """input p : Panel[event, lag 0ms]
input q : Panel[event, lag 0ms]
input s : Stream[event, lag 0ms]
feature reads = bar(asof(s, across(bar(p, 5s, sum), present(bar(p, 5s, count)), mean)), 10s, last)
feature scaled = bar(minmax(across(bar(p, 5s, sum), present(bar(p, 5s, count)), mean), expanding), 10s, last)
feature three = bar(shift(p, 2s) + shift(q, 1s) + p, 5s, sum)
label mixed = bar(lead(q, 3s) + shift(p, 500ms) + lead(p, 3s), 5s, count, at_start)
label bars = bar(bar(lead(p, 1s), 5s, sum) + shift(bar(q, 5s, count), 10s), 10s, sum)
label one = bar(across(bar(q, 5s, sum), present(bar(p, 5s, count)), mean) + shift(across(bar(p, 5s, sum), present(bar(p, 5s, count)), sum), 15s), 10s, max)
""",
]
FIXED_PANELS.append("""input p : Panel[bar 1s, lag 0ms]
input q : Panel[bar 1s, lag 0ms]
input m : Stream[bar 1s, lag 0ms]
let market = across(p, present(p), mean)
feature beta = paired(p, m, 5s, trailing, beta)
feature pq = paired(p, q, 4s, trailing, corr, 3)
feature mp = paired(m, p, 4s, trailing, cov)
label ahead = paired(p, market, 4s, centred, beta)
feature residual = p - paired(p, market, 6s, trailing, beta) * market
label reach = bar(paired(p, shift(q, 3s), 4s, trailing, cov), 5s, count)
""")
with open(os.path.join(ROOT, "examples", "many_stocks.hto"), encoding="utf-8") as _f:
    FIXED_PANELS.append(_f.read())


def lets_to_labels(src):
    """Turn every plain `let` of a stream or a panel into a `label`, so
    its values are returned. Returns None if the program does not type
    check."""
    with tempfile.NamedTemporaryFile("wb", suffix=".hto", delete=False) as f:
        f.write(src.encode("latin-1"))
        path = f.name
    try:
        report, _, code = check_ref.run(path)
    finally:
        os.unlink(path)
    if code != 0:
        return None
    types = report.splitlines()
    decls = eval_ref.parse(src)
    lines = src.split("\n")
    for decl, type_line in zip(decls, types):
        series = ": Stream[" in type_line or ": Panel[" in type_line
        if decl["word"] == "let" and decl["type_struct"] is None and series:
            (row, col), _ = decl["decl_span"]
            line = lines[row - 1]
            assert line[col - 1 : col + 2] == "let"
            lines[row - 1] = line[: col - 1] + "label" + line[col + 2 :]
    return "\n".join(lines)


def checked_lags(src, tmp):
    """{name: lag in ns, or None for future} for every stream and panel, from `htoc --check`."""
    path = os.path.join(tmp, "p.hto")
    with open(path, "wb") as f:
        f.write(src.encode("latin-1"))
    out = subprocess.run([HTOC, "--check", path], capture_output=True).stdout.decode("latin-1")
    lags = {}
    for line in out.splitlines():
        m = re.fullmatch(r"\w+ (\w+) : (?:Stream|Panel)\[.*, lag (\S+)\]", line)
        if m:
            lags[m.group(1)] = lag_from_text(m.group(2))
    return lags


def compile_program(src, tmp):
    """The generated Python, or the compiler's message if it refused."""
    path = os.path.join(tmp, "p.hto")
    with open(path, "wb") as f:
        f.write(src.encode("latin-1"))
    p = subprocess.run([HTOC, path], capture_output=True)
    if p.returncode != 0:
        return None, p.stderr.decode("latin-1")
    return p.stdout.decode("utf-8"), ""


# --- data ---


def random_value(rng):
    if rng.random() < 0.08:
        return eval_ref.NAN
    return round(rng.uniform(-10, 10), 3)


def random_stamps(rng, bar, low, high, near):
    """Timestamps in [low, high], increasing and distinct, on the grid if
    there is one. Usually some of them crowd around `near`, so that there
    are rows just before and just after the cut, where a leak would show."""
    if high < low:
        return []
    crowd = rng.random() < 0.85
    if bar is None:
        count = rng.choice([0, 1, 2, 5, 20, 60, 120])
        step = rng.choice([10**6, 10**6, 10**9, 1])  # mostly whole milliseconds
        stamps = {low + rng.randrange((high - low) // step + 1) * step for _ in range(count)}
        if crowd:
            for spacing in (10**6, 10**9):  # a millisecond apart, and a second apart
                stamps |= {near + j * spacing for j in range(-12, 13) if rng.random() < 0.6}
        return sorted(t for t in stamps if low <= t <= high)
    first = -(-low // bar)  # the first whole multiple at or after low
    last = high // bar
    if last < first:
        return []
    start = rng.randint(first, last)
    if crowd:
        start = max(first, min(last, near // bar - rng.choice([0, 2, 20, 100])))
    stop = min(last, start + rng.choice([0, 3, 30, 150]))
    return [k * bar for k in range(start, stop + 1) if rng.random() < 0.85]


SYMBOLS = ["AA", "B", "CCC", "D", "EE"]


def random_panel_value(rng, tied):
    """Like `random_value`, but with `tied` set the values come from a
    handful, so that stocks are often level and a rank or a `top` has
    to break the tie."""
    if rng.random() < 0.08:
        return eval_ref.NAN
    if tied:
        return float(rng.choice([-1, 0, 0, 1, 1, 2]))
    return round(rng.uniform(-10, 10), 3)


def random_panel(rng, bar, cut):
    """A stream for each of one to four symbols. Some first appear part
    way through, some stop part way through, and now and then one has no
    rows at all."""
    tied = rng.random() < 0.4
    panel = eval_ref.Panel()
    for symbol in rng.sample(SYMBOLS, rng.choice([1, 2, 2, 3, 3, 4])):
        low, high = BASE, BASE + SPAN
        shape = rng.random()
        near = cut + rng.choice([-30, -5, -1, 0, 1, 5, 30]) * 10**9
        if shape < 0.25:
            low = max(BASE, near)  # appears around the cut
        elif shape < 0.50:
            high = min(BASE + SPAN, near)  # stops around the cut
        elif shape < 0.56:
            panel[symbol] = []
            continue
        stamps = random_stamps(rng, bar, low, high, cut)
        panel[symbol] = [(t, random_panel_value(rng, tied)) for t in stamps]
    return panel


def random_universe(rng, bar, cut):
    """For each of a few symbols, the bars at which it is a member."""
    universe = eval_ref.Universe()
    for symbol in rng.sample(SYMBOLS, rng.choice([1, 2, 3, 4, 5])):
        universe[symbol] = random_stamps(rng, bar, BASE, BASE + SPAN, cut)
    return universe


def last_row(value):
    """The latest timestamp of any row of a stream or a panel, or None."""
    streams = value.values() if isinstance(value, eval_ref.Panel) else [value]
    stamps = [stream[-1][0] for stream in streams if isinstance(stream, list) and stream]
    return max(stamps) if stamps else None


def end_of_sample(data):
    """The latest timestamp of any row of any stream or panel in `data`."""
    stamps = [last_row(v) for v in data.values() if isinstance(v, (list, eval_ref.Panel))]
    stamps = [t for t in stamps if t is not None]
    return max(stamps) if stamps else None


def panel_changed_after(rng, bar, lag, old, cut, end):
    """A panel that agrees with `old` on every row available by the cut
    and is different after it, down to which symbols there are: a symbol
    may stop at the cut, carry on, come back, or appear for the first
    time. The whole panel may stop at the cut.

    New rows go no later than `end`, the end of the sample, which
    `changed_after` holds fixed. Where this panel's own rows stop, and
    where each symbol's rows stop, is not held fixed. That is the point
    of this test.
    """
    first_new = cut - lag + 1  # the earliest timestamp that was not available by the cut
    symbols = sorted(old)
    spare = [k for k in SYMBOLS if k not in old]
    if spare and rng.random() < 0.35:
        symbols.append(rng.choice(spare))  # a symbol nobody had heard of at the cut
    tied = rng.random() < 0.4
    quiet = rng.random() < 0.15  # nothing at all after the cut, for any symbol
    other = eval_ref.Panel()
    for symbol in symbols:
        rows = old.get(symbol, [])
        kept = [(t, v) for t, v in rows if t + lag <= cut]
        new = []
        if not quiet and end is not None and end >= first_new and rng.random() >= 0.25:
            new = random_stamps(rng, bar, max(first_new, BASE), end, cut)
            old_later = [t for t, _ in rows if t + lag > cut]
            if rng.random() < 0.5:
                new = sorted(set(new) | set(rng.sample(old_later, len(old_later) // 2)))
        other[symbol] = kept + [(t, random_panel_value(rng, tied)) for t in new]
    for symbol in symbols:
        if not other[symbol] and len(other) > 1 and rng.random() < 0.5:
            del other[symbol]  # no rows, and not there at all: the same thing
    return other


def universe_changed_after(rng, bar, lag, old, cut):
    """A universe that agrees with `old` on every membership known by
    the cut and is different after it."""
    first_new = cut - lag + 1
    symbols = sorted(old)
    spare = [k for k in SYMBOLS if k not in old]
    if spare and rng.random() < 0.35:
        symbols.append(rng.choice(spare))
    other = eval_ref.Universe()
    for symbol in symbols:
        kept = [t for t in old.get(symbol, []) if t + lag <= cut]
        new = []
        if rng.random() >= 0.25:
            new = random_stamps(rng, bar, max(first_new, BASE), BASE + SPAN, cut)
        other[symbol] = kept + new
    return other


def random_cut(rng):
    """A cut time: a whole second inside the data, plus a small offset, so
    that it falls on, just after or between rows of every grid in use."""
    second = BASE + rng.randrange(120, 1080) * 10**9
    return second + rng.choice([0, 0, 10**6, 2 * 10**6, 3 * 10**6, 5 * 10**8, 999 * 10**6])


def random_inputs(rng, decls, cut):
    """One stream, panel, universe or number for every input of the program."""
    data = {}
    for decl in decls:
        if decl["word"] != "input":
            continue
        kind = decl["type_struct"]
        if kind[0] == "stream":
            stamps = random_stamps(rng, kind[1], BASE, BASE + SPAN, cut)
            data[decl["name"]] = [(t, random_value(rng)) for t in stamps]
        elif kind[0] == "panel":
            data[decl["name"]] = random_panel(rng, kind[1], cut)
        elif kind[0] == "universe":
            data[decl["name"]] = random_universe(rng, kind[1], cut)
        elif kind[0] == "num":
            data[decl["name"]] = rng.choice([0.5, 1.0, 2.0, -3.0, 100.0])
        else:
            data[decl["name"]] = None  # a duration that arrives with the data is never used
    return data


def changed_after(rng, decls, data, cut):
    """The same data up to the cut, and different data after it.

    A row of an input counts as before the cut when it was available by
    then: its timestamp plus the input's declared lag is at or before
    the cut. Those rows are kept exactly. Everything later is replaced.

    One thing is held fixed besides: the sample as a whole ends at the
    moment it ended before, because every bar runs to a reach worked out
    from there, and live that moment is simply now. Where each single
    stream ends is not held fixed. A stream may stop at the cut, or run
    on to the end of the sample where before it stopped early: until
    docs/53 its bars ran to its own last row, and this test, which held
    that row fixed, could not see what that leaked.
    """
    other = {}
    end = end_of_sample(data)
    for decl in decls:
        if decl["word"] != "input":
            continue
        name, kind = decl["name"], decl["type_struct"]
        if kind[0] == "panel":
            other[name] = panel_changed_after(rng, kind[1], kind[2], data[name], cut, end)
            continue
        if kind[0] == "universe":
            other[name] = universe_changed_after(rng, kind[1], kind[2], data[name], cut)
            continue
        if kind[0] != "stream":
            other[name] = data[name]
            continue
        lag = kind[2]
        kept = [(t, v) for t, v in data[name] if t + lag <= cut]
        first_new = cut - lag + 1  # the earliest timestamp that was not available by the cut
        old_later = [t for t, _ in data[name] if t + lag > cut]
        choice = rng.random()
        if choice < 0.35:
            new = []  # the stream stops at the cut
        else:
            new = random_stamps(rng, kind[1], max(first_new, BASE), end if end is not None else BASE + SPAN, cut)
            if choice < 0.6:
                # Reuse some of the old later timestamps, with new values.
                new = sorted(set(new) | set(rng.sample(old_later, len(old_later) // 2)))
        other[name] = kept + [(t, random_value(rng)) for t in new if end is None or t <= end]
    # Keep the sample as a whole ending at the same moment. If the last row
    # of all has gone, some input gets a row there: one that had it, or any
    # stream of events, which can take a row at any moment. Not always the
    # one that had it, or a stream that held the last row could never be
    # seen to stop.
    if end is not None and end_of_sample(other) != end:
        holders = [d for d in decls if d["word"] == "input" and last_row(data[d["name"]]) == end]
        events = [d for d in decls if d["word"] == "input" and d["type_struct"][0] == "stream"
                  and d["type_struct"][1] is None]
        decl = rng.choice(holders + events)
        name = decl["name"]
        if decl["type_struct"][0] == "panel":
            symbol = rng.choice(sorted(other[name]))
            other[name][symbol] = other[name][symbol] + [(end, random_value(rng))]
        else:
            other[name] = sorted(set(other[name]) | {(end, random_value(rng))})
    return other


# --- running ---


def to_series(stream):
    index = pd.to_datetime([t for t, _ in stream], unit="ns", utc=True)
    return pd.Series([v for _, v in stream], index=index, dtype="float64")


def from_series(series):
    index = series.index
    if hasattr(index, "as_unit"):
        index = index.as_unit("ns")
    return list(zip((int(t) for t in index.asi8), (float(v) for v in series.to_numpy(dtype="float64"))))


def to_stamps(stamps):
    return pd.to_datetime(list(stamps), unit="ns", utc=True)


def flatten(outputs):
    """{name: stream} from {name: stream or panel}. A panel `f` becomes
    one entry `f[SYMBOL]` for each symbol that has a row. A symbol with
    no rows gets no entry, so a panel with an empty symbol and a panel
    without that symbol flatten to the same thing."""
    flat = {}
    for name, value in outputs.items():
        if isinstance(value, dict):
            for symbol, stream in value.items():
                if stream:
                    flat["%s[%s]" % (name, symbol)] = stream
        else:
            flat[name] = value
    return flat


def output_of(key):
    """The output a flattened entry belongs to: `f` for `f[AA]`."""
    return key.split("[")[0]


def run_generated(code, decls, data):
    """Run generated Python on the data. Returns {name: stream} for every
    output, with panels flattened."""
    namespace = {}
    exec(compile(code, "generated.py", "exec"), namespace)
    args = []
    for decl in decls:
        if decl["word"] != "input":
            continue
        value = data[decl["name"]]
        if isinstance(value, eval_ref.Panel):
            args.append({k: to_series(stream) for k, stream in value.items()})
        elif isinstance(value, eval_ref.Universe):
            args.append({k: to_stamps(stamps) for k, stamps in value.items()})
        else:
            args.append(to_series(value) if isinstance(value, list) else value)
    result = namespace["run"](*args)
    outputs = {}
    for group in ("features", "labels"):
        for name, series in result[group].items():
            if isinstance(series, dict):
                outputs[name] = {k: from_series(one) for k, one in series.items()}
            else:
                outputs[name] = from_series(series)
    outputs = flatten(outputs)
    # Which names came back as features and which as labels, in order.
    outputs_by_group = (list(result["features"]), list(result["labels"]))
    return outputs, outputs_by_group


def close(a, b):
    if a != a or b != b:
        return a != a and b != b
    if math.isinf(a) or math.isinf(b):
        return a == b
    return abs(a - b) <= 1e-6 * max(1.0, abs(a), abs(b))


def same_stream(a, b, exact):
    if [t for t, _ in a] != [t for t, _ in b]:
        return False
    for (_, x), (_, y) in zip(a, b):
        if exact:
            if not (x == y or (x != x and y != y)):
                return False
        elif not close(x, y):
            return False
    return True


def too_long(streams):
    return any(len(stream) > TOO_MANY_ROWS for stream in streams.values())


def has_infinity(streams):
    return any(math.isinf(v) for stream in streams.values() for _, v in stream)


def show(stream, limit=8):
    rows = ["%d: %r" % (t - BASE, v) for t, v in stream[:limit]]
    return "[" + ", ".join(rows) + (", ..." if len(stream) > limit else "") + "]"


# --- the runtime module on its own ---


def raises(kind, action):
    try:
        action()
    except kind:
        return True
    return False


def check_runtime():
    """The hand-written runtime module: what it accepts, refuses and returns."""
    import numpy as np

    def stamps(seconds):
        return pd.to_datetime([int(x * 10**9) for x in seconds], unit="ns", utc=True)

    good = pd.Series([1.0, 2.0, 3.0], index=stamps([1, 2, 3]))
    problems = []
    if not hto_rt.as_stream("x", good).equals(good):
        problems.append("a good event stream is changed on the way in")
    if not hto_rt.as_stream("x", good, bar=pd.Timedelta("1s")).equals(good):
        problems.append("a stream on its grid is refused or changed")
    if not raises(TypeError, lambda: hto_rt.as_stream("x", [1.0, 2.0])):
        problems.append("a list is accepted as a stream")
    if not raises(TypeError, lambda: hto_rt.as_stream("x", pd.Series([1.0, 2.0]))):
        problems.append("a Series without timestamps is accepted")
    if not raises(ValueError, lambda: hto_rt.as_stream("x", pd.Series([1.0, 2.0], index=stamps([2, 1])))):
        problems.append("timestamps that go backwards are accepted")
    if not raises(ValueError, lambda: hto_rt.as_stream("x", pd.Series([1.0, 2.0], index=stamps([1, 1])))):
        problems.append("a repeated timestamp is accepted")
    off_grid = pd.Series([1.0, 2.0, 3.0], index=stamps([1, 2.5, 3]))
    if not raises(ValueError, lambda: hto_rt.as_stream("x", off_grid, bar=pd.Timedelta("1s"))):
        problems.append("a row between grid points is accepted on a bar grid")
    if raises(Exception, lambda: hto_rt.as_stream("x", off_grid)):
        problems.append("an event stream is held to a grid")
    if hasattr(good.index, "as_unit"):
        coarse = pd.Series([1.0, 2.0], index=stamps([1, 2]).as_unit("s"))
        if hto_rt.as_stream("x", coarse).index.unit != "ns":
            problems.append("an index in whole seconds is not brought to nanoseconds")
    nan = np.nan
    cases = [([nan, 2.0, 3.0, nan], 2.0, 3.0), ([5.0], 5.0, 5.0), ([nan, nan], nan, nan), ([], nan, nan)]
    for values, first, last in cases:
        array = np.array(values, dtype="float64")
        got_first, got_last = hto_rt.first_valid(array), hto_rt.last_valid(array)
        if not (close(got_first, first) and close(got_last, last)):
            problems.append("first_valid and last_valid of %r give %r and %r" % (values, got_first, got_last))
    # Constant series, chosen because rounding spoils each in a different
    # way: the first when summed the ordinary way, the others even when the
    # sum is exact and only the division by the count rounds.
    for value, copies in ((4.212, 28), (-7.081, 13), (0.1, 3)):
        flat = pd.Series([value] * copies, index=stamps(range(copies)))
        for mode in ("expanding", "full_sample"):
            if not hto_rt.zscore(flat, mode).isna().all():
                problems.append(
                    "the %s z-score of %d copies of %r is not missing" % (mode, copies, value)
                )
    # Windows and bars whose values are all the same. The history before
    # them is varied on purpose: what pandas leaves behind from rows that
    # have slid out of a window is what spoils the zero.
    rng = random.Random(12)
    for trial in range(40):
        history = [rng.uniform(-1e-3, 1e-3) for _ in range(rng.randrange(50, 1500))]
        value = round(rng.uniform(-10, 10), 3) if trial % 2 else 0.0
        series = pd.Series(history + [value] * 12, index=stamps(range(len(history) + 12)))
        windows = series.rolling(pd.Timedelta("5s"), closed="right")
        spread = hto_rt.rolling_std(windows)
        if not (spread.iloc[-6:] == 0.0).all():
            problems.append("the spread of a window holding five copies of %r is not exactly zero" % value)
            break
        if not (windows.mean().iloc[-6:] == value).all():
            problems.append("the mean of a window holding five copies of %r is not exactly that" % value)
            break
        ordinary = windows.std().iloc[: len(history)]
        if not all(close(a, b) for a, b in zip(spread.iloc[: len(history)], ordinary)):
            problems.append("rolling_std changes the spread of an ordinary window")
            break
    # A minimum count is a count of values. Here the windows hold three
    # rows nearly everywhere and two values only from the fifth row on.
    holes = pd.Series([1.0, nan, nan, 4.0, 5.0, nan, 7.0, 8.0], index=stamps(range(8)))
    counted = hto_rt.rolling_count(holes.rolling(pd.Timedelta("3s"), closed="right"), 2)
    wanted = [nan, nan, nan, nan, 2.0, 2.0, 2.0, 2.0]
    if not all(close(x, y) for x, y in zip(counted.tolist(), wanted)):
        problems.append("a count of at least two values gives %r on %r" % (counted.tolist(), holes.tolist()))
    alone = pd.Series([3.0, nan, nan], index=stamps([0, 1, 2]))
    if not hto_rt.rolling_std(alone.rolling(pd.Timedelta("2s"), closed="right")).isna().all():
        problems.append("the spread of a window holding one value is not missing")
    for value, copies in ((-7.081, 13), (0.1, 3), (4.212, 28), (9.917, 7)):
        flat = pd.Series([value] * copies, index=stamps([0.01 * (i + 1) for i in range(copies)]))
        mean = hto_rt.bar(flat, pd.Timedelta("1s"), "mean").iloc[0]
        spread = hto_rt.bar(flat, pd.Timedelta("1s"), "std").iloc[0]
        if mean != value or spread != 0.0:
            problems.append("a bar of %d copies of %r has mean %r and spread %r" % (copies, value, mean, spread))
    long = pd.Series([1.0, 2.0], index=stamps([0, 3600]))
    # One-millisecond bars over an hour are 3.6 million rows, above the limit
    # set at the top of this file. One-nanosecond bars would test the same
    # thing, but without the limit they ask for so much memory that the
    # process is killed, which says nothing.
    if not raises(hto_rt.TooManyBars, lambda: hto_rt.bar(long, pd.Timedelta("1ms"), "sum")):
        problems.append("one-millisecond bars over an hour, above the limit, are attempted")
    if len(hto_rt.bar(long, pd.Timedelta("1min"), "sum")) != 61:
        problems.append("one-minute bars over an hour are not 61 rows")
    for problem in problems:
        print("RUNTIME: " + problem)
    return not problems


def check_grid_is_enforced(tmp):
    """Generated code must refuse an input that is off its declared grid."""
    src = "input b : Stream[bar 1s, lag 0ms]\nlabel c = b\n"
    code, message = compile_program(src, tmp)
    if code is None:
        print("htoc refused a one-line program:\n" + message)
        return False
    decls = eval_ref.parse(src)
    on_grid = {"b": [(BASE, 1.0), (BASE + 10**9, 2.0)]}
    off_grid = {"b": [(BASE, 1.0), (BASE + 10**9 + 5 * 10**8, 2.0)]}
    run_generated(code, decls, on_grid)
    if not raises(ValueError, lambda: run_generated(code, decls, off_grid)):
        print("generated code accepted a `bar 1s` input with a row at half past a second")
        return False
    return True


def check_constant_windows(tmp):
    """Generated code must give a window of identical values a spread of
    exactly zero, so that dividing by it gives missing and not a number."""
    src = (
        "input a : Stream[bar 1s, lag 0ms]\n"
        "label spread = rolling(a, 5s, trailing, std)\n"
        "label ratio = rolling(a, 3s, trailing, mean) / rolling(a, 5s, trailing, std)\n"
        "label centred = rolling(a, 4s, centred, std)\n"
    )
    code, message = compile_program(src, tmp)
    if code is None:
        print("htoc refused a program of rolling standard deviations:\n" + message)
        return False
    decls = eval_ref.parse(src)
    # These seeds were picked by search: on each, pandas 3.0.5 left to itself
    # returns a spread that is not zero for the flat stretch at the end. On
    # a version that never does, this check cannot fail, and the expect
    # tests are what hold the generated text in place.
    for seed in (133, 139, 219, 331, 385, 39):
        rng = random.Random(seed)
        history = [rng.uniform(-1e-3, 1e-3) for _ in range(rng.randrange(60, 300))]
        values = history + [0.0] * 12
        data = {"a": [(BASE + i * 10**9, v) for i, v in enumerate(values)]}
        want_groups = eval_ref.run(decls, data)
        got = run_generated(code, decls, data)[0]
        for name, want in want_groups["labels"].items():
            for (t, x), (_, y) in zip(got[name], want):
                exact_zero = y == 0.0 and name != "ratio"
                if (exact_zero and x != 0.0) or not close(x, y):
                    print("`%s` over a stretch of identical values: generated %r, reference %r, at second %d"
                          % (name, x, y, (t - BASE) // 10**9))
                    return False
    return True


def check_fill_keeps_to_the_past(tmp, compare_values=True):
    """A fill must put its number where a value is missing, and must not
    reach for a neighbouring value to put there instead.

    The random leak test catches a fill that reads the next value only
    when a cut happens to fall inside a gap, which it did on one seed in
    three. So here the gap is built on purpose: trades in the first two
    seconds, nothing for five, then more. The data after second four is
    changed, and the filled bars of the quiet stretch must not notice.
    """
    src = (
        "input a : Stream[event, lag 0ms]\n"
        "feature flow = fill(bar(a, 1s, sum), 0)\n"
        "feature total = rolling(fill(bar(a, 1s, sum), 0), 3s, trailing, sum)\n"
        "feature held = fill(bar(a, 1s, last), -1) + 1\n"
    )
    code, message = compile_program(src, tmp)
    if code is None:
        print("htoc refused a program of fills:\n" + message)
        return False
    decls = eval_ref.parse(src)
    at = [0.5, 1.5, 7.5, 8.5, 9.25]
    stamps = [BASE + int(second * 10**9) for second in at]
    cut = BASE + 4 * 10**9
    before = {"a": list(zip(stamps, [1.0, 2.0, 3.0, 4.0, 5.0]))}
    after = {"a": list(zip(stamps, [1.0, 2.0, 30.0, 40.0, 50.0]))}
    got = run_generated(code, decls, before)[0]
    again = run_generated(code, decls, after)[0]
    want_groups = eval_ref.run(decls, before)
    for name, want in want_groups["features"].items():
        if compare_values and (len(got[name]) != len(want) or not all(
            t == u and close(x, y) for (t, x), (u, y) in zip(got[name], want)
        )):
            print("`%s`, a fill over a quiet stretch: generated %r, reference %r" % (name, got[name], want))
            return False
        known = [row for row in got[name] if row[0] <= cut]
        known_again = [row for row in again[name] if row[0] <= cut]
        if known != known_again:
            print("THE FUTURE LEAKED through a fill: `%s` up to second four is %r, and with later data "
                  "changed it is %r" % (name, [v for _, v in known], [v for _, v in known_again]))
            return False
    return True


def check_min_count_counts_values(tmp):
    """A minimum count is a count of values that are present. A row that
    is there but missing does not count towards it, for any aggregation.

    pandas holds a `count` to a minimum number of rows instead, so this
    is the case the generated code has to get right on purpose.
    """
    src = (
        "input a : Stream[bar 1s, lag 0ms]\n"
        "feature n = rolling(a, 3s, trailing, count, 2)\n"
        "feature m = rolling(a, 3s, trailing, mean, 2)\n"
        "feature s = rolling(a, 3s, trailing, std, 3)\n"
        "label c = rolling(a, 3s, centred, count, 2)\n"
        "feature last_ = rolling(a, 3s, trailing, last, 2)\n"
        "feature plain = rolling(a, 3s, trailing, count)\n"
    )
    code, message = compile_program(src, tmp)
    if code is None:
        print("htoc refused a program of minimum counts:\n" + message)
        return False
    decls = eval_ref.parse(src)
    nan = eval_ref.NAN
    values = [1.0, nan, nan, 4.0, 5.0, nan, 7.0, 8.0, nan, nan, nan, 12.0]
    data = {"a": [(BASE + i * 10**9, v) for i, v in enumerate(values)]}
    got = run_generated(code, decls, data)[0]
    want_groups = eval_ref.run(decls, data)
    want = dict(want_groups["features"], **want_groups["labels"])
    by_hand = {"n": [nan, nan, nan, nan, 2.0, 2.0, 2.0, 2.0, 2.0, nan, nan, nan]}
    for name in sorted(want):
        if not same_stream(got[name], want[name], exact=False):
            print("`%s`, a window with a minimum count over rows that are missing:" % name)
            print("  generated: %r" % [v for _, v in got[name]])
            print("  reference: %r" % [v for _, v in want[name]])
            return False
    if not all(close(x, y) for (_, x), y in zip(got["n"], by_hand["n"])):
        print("`n`, a count of at least two values, is %r and by hand it is %r"
              % ([v for _, v in got["n"]], by_hand["n"]))
        return False
    return True


def check_fill_from_a_late_stream(tmp):
    """A fill from a second stream is as late as the later of the two.

    The second stream here is two seconds ahead, so the filled stream must
    be typed two seconds late and must keep that promise: with everything
    after second four changed, its rows up to second two must not move.
    Its rows at seconds three and four must move, or this test could not
    see a leak at all. The two features must not move up to second four.
    """
    src = (
        "input a : Stream[bar 1s, lag 0ms]\n"
        "input b : Stream[bar 1s, lag 0ms]\n"
        "label late = fill(a, lead(b, 2s))\n"
        "feature safe = fill(a, shift(b, 1s))\n"
        "feature slow = fill(rolling(a, 2s, trailing, mean, 2), b)\n"
    )
    code, message = compile_program(src, tmp)
    if code is None:
        print("htoc refused a program of fills from a stream:\n" + message)
        return False
    decls = eval_ref.parse(src)
    lags = checked_lags(src, tmp)
    nan = eval_ref.NAN
    cut = BASE + 4 * 10**9
    a_values = [1.0, nan, 3.0, nan, nan, 6.0, nan, 8.0, 9.0, 10.0]
    b_values = [10.0 * (i + 1) for i in range(12)]  # two rows more than a has
    before = {
        "a": [(BASE + i * 10**9, v) for i, v in enumerate(a_values)],
        "b": [(BASE + i * 10**9, v) for i, v in enumerate(b_values)],
    }
    after = {
        "a": [(t, v if t <= cut else (nan if v == v else -1.0)) for t, v in before["a"]],
        "b": [(t, v if t <= cut else -v) for t, v in before["b"]],
    }
    got = run_generated(code, decls, before)[0]
    again = run_generated(code, decls, after)[0]
    want_groups = eval_ref.run(decls, before)
    want = dict(want_groups["features"], **want_groups["labels"])
    for name in sorted(want):
        if not same_stream(got[name], want[name], exact=False):
            print("`%s`, a fill from a second stream:" % name)
            print("  generated: " + show(got[name], 12))
            print("  reference: " + show(want[name], 12))
            return False
        lag = lags.get(name)
        if lag is None:
            print("`%s` has no finite lag, so the checker promises nothing about it" % name)
            return False
        known = [row for row in got[name] if row[0] + lag <= cut]
        known_again = [row for row in again[name] if row[0] + lag <= cut]
        if not same_stream(known, known_again, exact=True):
            print("THE FUTURE LEAKED through a fill from a stream: `%s`, typed with lag %d ns, is %r up "
                  "to the cut and %r with later data changed"
                  % (name, lag, [v for _, v in known], [v for _, v in known_again]))
            return False
    as_if_safe = [row for row in got["late"] if row[0] <= cut]
    as_if_safe_again = [row for row in again["late"] if row[0] <= cut]
    if same_stream(as_if_safe, as_if_safe_again, exact=True):
        print("`late` fills from two seconds ahead and did not change when the future did, so this "
              "test could not have seen a leak")
        return False
    return True


def compiled_outputs(tmp, src, data):
    """Compile `src` and run it. Returns (flattened outputs, lags), or None
    after printing why not."""
    code, message = compile_program(src, tmp)
    if code is None:
        print("htoc refused a program it should compile:\n%s\n%s" % (src, message))
        return None
    decls = eval_ref.parse(src)
    return run_generated(code, decls, data)[0], checked_lags(src, tmp)


def seconds(rows):
    """[(seconds after BASE, value)] as a stream."""
    return [(BASE + int(round(t * 10**9)), float(v)) for t, v in rows]


def before(outputs, cut):
    """The rows at or before the cut, for every flattened output."""
    return {
        name: [(t, v) for t, v in rows if t <= cut]
        for name, rows in outputs.items()
        if any(t <= cut for t, _ in rows)
    }


COMINGS_AND_GOINGS = """input p : Panel[event, lag 0ms]
input x : Stream[event, lag 0ms]
input q : Panel[event, lag 0ms]
input u : Universe[bar 1s, lag 0ms]
input r : Panel[bar 1s, lag 0ms]
let n = bar(p, 1s, count)
let price = bar(p, 1s, last)
feature listed = across(n, present(n), count)
feature active = across(fill(price, 0), present(fill(price, 0)), count)
let clock = bar(x, 1s, count)
feature beside = across(fill(asof(clock, price), 0), present(fill(asof(clock, price), 0)), count)
feature filled = across(fill(clock, n), present(fill(clock, n)), count)
feature summed = across(fill(n + clock, 0), present(fill(n + clock, 0)), count)
feature rank = across(price, present(price), rank)
feature rows = n
let m = bar(q, 1s, count)
feature both = across(fill(n + m, 0), present(fill(n + m, 0)), count)
feature tail = bar(across(price, u, demean), 2s, count)
feature tail_sum = bar(across(n, u, sum), 2s, count)
feature tail_bars = bar(across(r, present(r), sum), 2s, count)
feature tail_each = bar(r, 2s, count)
label hindsight = across(n, ever(price), count)
"""


def check_stocks_that_come_and_go(tmp):
    """The test that many stocks were built for.

    Two days that are the same up to the cut at 10 seconds. In the first,
    every stock in the panel `p` has stopped by 8 seconds and stock C does
    not exist. In the second, A and B trade on to the end and C appears
    at 15 seconds. The sample ends at the same moment on both days, since
    the stream `x` and the panel `q` run on to the end on both. Stock D
    sends one row with no price in it at 2.5 seconds on both days, and a
    real price at 16.5 seconds on the second day only. Nobody standing
    at 10 seconds can tell the two days apart, so no feature may
    differ at or before 10 seconds: not its values, and not which rows it
    has. Most features here count the members of a universe built from
    rows, which is where a stock that is about to appear or to vanish
    would show.

    A second panel `q` has stock A on both days and stock B on the second
    day only, from 14 seconds. And a universe `u` lists A and B up to 8
    seconds on both days, and again from 11 seconds on the second day
    only. `tail` and `tail_sum` put the result of an `across` into bars,
    which would show it if the rows of that result depended on who is a
    member later.

    A third panel `r` arrives already in one-second bars, and its rows
    stop at 8 seconds on the first day and run to 20 on the second.
    `tail_bars` sums it across stocks, which gives one stream, and puts
    that into two-second bars. `tail_each` puts each stock into bars. If
    either ran its bars only as far as the rows of `r` go, the bar at 10
    seconds would exist on the second day and not on the first.

    The label counts the stocks that ever have a price, which reads the
    whole day: D is one of them on the second day only. It must differ.
    If it did not, this check could not see anything.
    """
    cut = BASE + 10 * 10**9
    a_early = seconds([(0.5, 10.0), (3.5, 11.0), (7.5, 12.0)])
    a_later = seconds([(12.5, 13.0), (19.5, 14.0)])
    b_early = seconds([(1.5, 20.0), (4.5, 21.0), (7.9, 22.0)])
    b_later = seconds([(13.5, 23.0), (18.5, 24.0)])
    c_rows = seconds([(15.5, 30.0), (17.5, 31.0)])
    x_rows = seconds([(0.25, 1.0), (2.25, 2.0), (6.25, 3.0), (9.25, 4.0), (14.25, 5.0), (19.25, 6.0)])
    d_early = seconds([(2.5, eval_ref.NAN)])
    d_later = seconds([(16.5, 5.0)])
    q_a = seconds([(0.75, 1.0), (5.75, 1.0), (19.75, 1.0)])
    q_b = seconds([(14.75, 1.0), (16.75, 1.0)])
    early = [BASE + k * 10**9 for k in range(1, 9)]
    later = [BASE + k * 10**9 for k in range(11, 21)]
    quiet = {
        "p": eval_ref.Panel(A=a_early, B=b_early, D=d_early),
        "x": x_rows,
        "q": eval_ref.Panel(A=q_a),
        "u": eval_ref.Universe(A=early, B=early),
        "r": eval_ref.Panel(A=[(t, 1.0) for t in early], B=[(t, 2.0) for t in early[2:]]),
    }
    busy = {
        "p": eval_ref.Panel(A=a_early + a_later, B=b_early + b_later, C=c_rows, D=d_early + d_later),
        "x": x_rows,
        "q": eval_ref.Panel(A=q_a, B=q_b),
        "u": eval_ref.Universe(A=early + later, B=early + later),
        "r": eval_ref.Panel(A=[(t, 1.0) for t in early + later], B=[(t, 2.0) for t in early[2:] + later]),
    }
    first = compiled_outputs(tmp, COMINGS_AND_GOINGS, quiet)
    second = compiled_outputs(tmp, COMINGS_AND_GOINGS, busy)
    if first is None or second is None:
        return False
    (got_quiet, lags), (got_busy, _) = first, second
    features = lambda outputs: {k: v for k, v in outputs.items() if output_of(k) != "hindsight"}  # noqa: E731
    then_quiet, then_busy = before(features(got_quiet), cut), before(features(got_busy), cut)
    names = sorted(set(then_quiet) | set(then_busy))
    differ = [k for k in names if not same_stream(then_quiet.get(k, []), then_busy.get(k, []), exact=True)]
    if differ:
        print("a stock that was about to stop, or one about to appear, changed a feature beforehand:")
        for name in differ:
            if True:
                print("  `%s` on the day they all stop and C never comes: %s" % (name, show(then_quiet.get(name, []), 12)))
                print("  `%s` on the day they carry on and C appears: %s" % (name, show(then_busy.get(name, []), 12)))
        return False
    # What the features should be, worked out by hand. One-second bars end
    # at 1s, 2s and so on. A has bars from 1s, B from 2s and D from 3s.
    listed = dict(then_quiet["listed"])
    want = {1: 1.0, 2: 2.0, 3: 3.0, 5: 3.0, 9: 3.0, 10: 3.0}
    for second_, count in want.items():
        if listed.get(BASE + second_ * 10**9) != count:
            print("`listed` at %ds should count %s stocks and gives %r"
                  % (second_, count, listed.get(BASE + second_ * 10**9)))
            return False
    if "rows[C]" in then_busy or "rows[C]" in then_quiet:
        print("stock C has rows from before it first traded")
        return False
    if [t for t, _ in then_quiet["rows[B]"]] != [BASE + k * 10**9 for k in range(2, 11)]:
        print("stock B should have a bar for every second from 2 to 10 on the day it stops at 8: "
              + show(then_quiet["rows[B]"], 12))
        return False
    if lags.get("hindsight", 0) is not None:
        print("the checker gave `hindsight`, which uses `ever`, a finite lag")
        return False
    if same_stream(before({"h": got_quiet["hindsight"]}, cut)["h"],
                   before({"h": got_busy["hindsight"]}, cut)["h"], exact=True):
        print("a count over `ever` did not change when a stock appeared later, so this check is blind")
        return False
    return True


def check_a_stream_that_stops(tmp):
    """The leak of docs/53, on two days written by hand.

    The days are the same up to the cut at 10 seconds. On the first, the
    stream `s` stops at 6.5 seconds. On the second it trades again at
    12.5 and 18.5. The stream `c` and the one-second grid `g` run to 20
    seconds on both, so the sample ends at the same moment. Nobody
    standing at 10 seconds can tell the days apart, so no feature may
    differ at or before 10 seconds.

    Until docs/53 the bars of `s` ran to its own last row. On the first
    day its last bar ended at 7 seconds, and `stale` at `c`'s rows at
    8.25 and 9.25 read that bar's count of 1. On the second day the bars
    at 8 and 9 existed, empty, and it read 0. The label reads 5 seconds
    ahead, and must differ, or this check could not see anything.
    """
    cut = BASE + 10 * 10**9
    s_early = seconds([(0.5, 1.0), (3.5, 2.0), (6.5, 3.0)])
    s_later = seconds([(12.5, 4.0), (18.5, 5.0)])
    c_rows = seconds([(1.25, 1.0), (4.25, 2.0), (7.25, 3.0), (8.25, 4.0), (9.25, 5.0),
                      (14.25, 6.0), (19.25, 7.0)])
    g_rows = [(BASE + k * 10**9, float(k)) for k in range(1, 21)]
    first = compiled_outputs(tmp, STREAMS_THAT_STOP, {"s": s_early, "c": c_rows, "g": g_rows})
    second = compiled_outputs(tmp, STREAMS_THAT_STOP, {"s": s_early + s_later, "c": c_rows, "g": g_rows})
    if first is None or second is None:
        return False
    (got_quiet, lags), (got_busy, _) = first, second
    features = lambda outputs: {k: v for k, v in outputs.items() if output_of(k) != "ahead"}  # noqa: E731
    then_quiet, then_busy = before(features(got_quiet), cut), before(features(got_busy), cut)
    differ = [k for k in sorted(set(then_quiet) | set(then_busy))
              if not same_stream(then_quiet.get(k, []), then_busy.get(k, []), exact=True)]
    if differ:
        print("a stream that was about to trade again changed a feature beforehand:")
        for name in differ:
            print("  `%s` on the day `s` stops: %s" % (name, show(then_quiet.get(name, []), 12)))
            print("  `%s` on the day `s` trades again: %s" % (name, show(then_busy.get(name, []), 12)))
        return False
    # By hand: the bars of `s` run on through quiet time on the day it
    # stops, so at 8.25 and 9.25 `stale` reads an empty bar.
    stale = dict(then_quiet["stale"])
    for t in (8.25, 9.25):
        if stale.get(BASE + int(t * 10**9)) != 0.0:
            print("`stale` at %ss should read an empty bar, a count of 0, and gives %r"
                  % (t, stale.get(BASE + int(t * 10**9))))
            return False
    if lags.get("ahead") != 5 * 10**9:
        print("the checker should give `ahead`, which leads by 5 seconds, a lag of 5 seconds: %r"
              % lags.get("ahead"))
        return False
    if same_stream(before({"a": got_quiet["ahead"]}, cut)["a"],
                   before({"a": got_busy["ahead"]}, cut)["a"], exact=True):
        print("a label that reads 5 seconds ahead did not change when `s` traded again, so this check is blind")
        return False
    return True


def check_a_panel_reads_a_stream(tmp):
    """A stream that a panel only reads is not cut at the symbol's first row.

    Stock A first trades at 5 seconds. The stream x said 10 at 1 second
    and 20 at 7 seconds. `asof(p, x)` at A's row at 5 seconds is the
    latest thing x said by then, which is 10, from before A existed. That
    is not a leak: it is the past. The row is A's own.

    Where the stream gives the rows, it is cut. `asof(x, p)` has no row
    for A at 1 second, and neither has `x + p`.

    Found on real data in milestone 20, where the first version cut the
    stream in both cases and every stock lost the index level it should
    have read at its first bar.
    """
    src = ("input p : Panel[event, lag 0ms]\ninput x : Stream[event, lag 0ms]\n"
           "feature read = asof(p, x)\nfeature filled = fill(p, x)\n"
           "feature rows = asof(x, p)\nfeature both = x + p\n")
    nan = eval_ref.NAN
    data = {
        "p": eval_ref.Panel(A=seconds([(5, 1.0), (7, nan), (9, 3.0)])),
        "x": seconds([(1, 10.0), (7, 20.0), (8, 30.0)]),
    }
    result = compiled_outputs(tmp, src, data)
    if result is None:
        return False
    got = result[0]
    want = {
        "read[A]": seconds([(5, 10.0), (7, 20.0), (9, 30.0)]),
        "filled[A]": seconds([(5, 1.0), (7, 20.0), (9, 3.0)]),
        "rows[A]": seconds([(7, nan), (8, nan)]),
        "both[A]": seconds([(5, nan), (7, nan), (8, nan), (9, nan)]),
    }
    problems = [
        "`%s` is %s and should be %s" % (name, show(got.get(name, [])), show(rows))
        for name, rows in want.items()
        if not same_stream(got.get(name, []), rows, exact=True)
    ]
    for problem in problems:
        print("a panel reading a stream: " + problem)
    return not problems


def check_minmax_by_hand(tmp):
    """minmax against values worked out by hand.

    The stream is 3, 1, missing, 5, 5, 2. So far, the range is nothing
    at the first row, then 1 to 3, then 1 to 5. Over the whole sample it
    is 1 to 5 at every row. A missing value stays missing and does not
    count. A stream that never changes has no range, so every row of it
    is missing, in both forms and for each stock of a panel.
    """
    src = ("input s : Stream[event, lag 0ms]\ninput flat : Stream[event, lag 0ms]\ninput p : Panel[event, lag 0ms]\n"
           "feature so_far = minmax(s, expanding)\nlabel whole = minmax(s, full_sample)\n"
           "feature flat_so_far = minmax(flat, expanding)\nlabel flat_whole = minmax(flat, full_sample)\n"
           "feature each = minmax(p, expanding)\nlabel each_whole = minmax(p, full_sample)\n")
    nan = eval_ref.NAN
    rows = [(1, 3.0), (2, 1.0), (3, nan), (4, 5.0), (5, 5.0), (6, 2.0)]
    data = {
        "s": seconds(rows),
        "flat": seconds([(1, 7.0), (2, 7.0), (3, 7.0)]),
        "p": eval_ref.Panel(A=seconds(rows), B=seconds([(2, 4.0), (3, 4.0)]), C=seconds([(1, 10.0), (5, 20.0)])),
    }
    result = compiled_outputs(tmp, src, data)
    if result is None:
        return False
    got = result[0]
    so_far = seconds([(1, nan), (2, 0.0), (3, nan), (4, 1.0), (5, 1.0), (6, 0.25)])
    whole = seconds([(1, 0.5), (2, 0.0), (3, nan), (4, 1.0), (5, 1.0), (6, 0.25)])
    none = seconds([(1, nan), (2, nan), (3, nan)])
    want = {
        "so_far": so_far, "whole": whole, "flat_so_far": none, "flat_whole": none,
        "each[A]": so_far, "each_whole[A]": whole,
        "each[B]": seconds([(2, nan), (3, nan)]), "each_whole[B]": seconds([(2, nan), (3, nan)]),
        "each[C]": seconds([(1, nan), (5, 1.0)]), "each_whole[C]": seconds([(1, 0.0), (5, 1.0)]),
    }
    groups = eval_ref.run(eval_ref.parse(src), data)
    reference = flatten(dict(groups["features"], **groups["labels"]))
    problems = []
    for name, rows in want.items():
        for who, found in (("the generated code", got), ("the reference", reference)):
            if not same_stream(found.get(name, []), rows, exact=True):
                problems.append("from %s `%s` is %s and should be %s" % (who, name, show(found.get(name, [])), show(rows)))
    for problem in problems:
        print("minmax by hand: " + problem)
    return not problems


TEN_ROWS = [-1.533, 7.881, -3.354, -6.015, -8.62, -1.021, 3.899, 0.404, 0.42, 6.616]
TEN_ROWS_SUM = -1.3229999999999986  # carried left to right; the exactly rounded sum ends in 88


def check_infinite_windows():
    """Trailing sums, means, spreads and `paired` on data with +inf and -inf.

    The programs above set such data aside, because pandas' own windows
    (min, max, centred ones) pass over infinite values. The runtime's own
    trailing windows do not, and must give what exact arithmetic gives: a
    window holding +inf has a sum and a mean of +inf, missing with -inf
    there too, and a spread that is missing. One infinite value once made
    every later window of its block missing, including windows it had
    left.
    """
    rng = random.Random(41)
    rows = 0
    for trial in range(200):
        n = rng.randint(1, 60)
        seconds = sorted(rng.sample(range(1, 100_000), n))
        values = [eval_ref.NAN if rng.random() < 0.1 else round(rng.gauss(0, 1), 2) for _ in seconds]
        for _ in range(rng.randint(1, 3)):
            values[rng.randrange(n)] = rng.choice([math.inf, -math.inf])
        if trial % 9 == 0:
            values = [math.inf] * n
        other = [eval_ref.NAN if rng.random() < 0.1 else round(rng.gauss(0, 1), 2) for _ in seconds]
        stream = [(BASE + ms * 10**6, v) for ms, v in zip(seconds, values)]
        paired_with = [(t, v) for (t, _), v in zip(stream, other) if rng.random() < 0.8]
        series = to_series(stream)
        width = pd.Timedelta(("1s", "5s", "30s")[trial % 3])
        windows = series.rolling(width, closed="right")
        cases = [("rolling %s" % how, getattr(hto_rt, "rolling_" + how)(windows),
                  eval_ref.rolling(stream, width.value, "trailing", how)) for how in ("sum", "mean", "std")]
        cases += [("paired %s" % how, hto_rt.paired(series, to_series(paired_with), width, how),
                   eval_ref.paired(stream, paired_with, width.value, "trailing", how)) for how in ("cov", "corr", "beta")]
        for what, got, want in cases:
            got = from_series(got)
            if not same_stream(got, want, exact=False):
                print("INFINITE VALUES: `%s` over %s differs from the reference" % (what, width))
                print("  data:      " + show(stream, 12))
                print("  generated: " + show(got, 12))
                print("  reference: " + show(want, 12))
                return False
            rows += len(want)
    return rows


def check_bars_are_added_up_here():
    """The sum, mean and standard deviation of a bar are worked out by the
    runtime and not by pandas. Returns a sentence saying what was found,
    or None after printing what is wrong.

    Three things are required. The runtime has a quick way and a plain
    way of adding a bar up, and the two must give the same digits. The
    result must be within rounding of what pandas makes of the same
    bars, and on a pandas before 3.1, where pandas adds a group up the
    same way, identical to it. And ten rows that pandas 3.1.1 adds up
    two ways, according to whether a value somewhere else in the series
    is missing, must come to one sum here.
    """
    import numpy as np

    old_pandas = tuple(int(part) for part in pd.__version__.split(".")[:2]) < (3, 1)
    rng = random.Random(27)
    problems, bars, differ = [], 0, 0
    kept = hto_rt.ONE_AT_A_TIME_BELOW
    try:
        for trial in range(150):
            n = rng.randint(1, 500)
            stamps = sorted(rng.sample(range(1, 200_000), n))
            scale, digits = 10.0 ** rng.randint(-3, 5), rng.randint(0, 5)
            values = [round(rng.gauss(0, 1) * scale, digits) for _ in stamps]
            if trial % 5 == 4:
                values = [values[0]] * n
            if trial % 3 == 0:
                values = [eval_ref.NAN if rng.random() < 0.2 else v for v in values]
            if trial % 11 == 10:
                values[rng.randrange(n)] = math.inf
                values[rng.randrange(n)] = -math.inf if trial % 2 else math.inf
            series = to_series([(BASE + ms * 10**6, v) for ms, v in zip(stamps, values)])
            width = pd.Timedelta(("1s", "2s", "7s", "1min")[trial % 4])
            stamp = "at_start" if trial % 2 else "at_end"
            own = series.resample(width, closed="right", label="right" if stamp == "at_end" else "left", origin="epoch")
            largest = max([abs(v) for v in values if v == v and not math.isinf(v)] + [1.0])
            for how in ("sum", "mean", "std"):
                results = []
                for below in (0, kept, 10**9):
                    hto_rt.ONE_AT_A_TIME_BELOW = below
                    results.append(hto_rt.bar(series, width, how, stamp))
                for other in results[1:]:
                    if not (other.index.equals(results[0].index) and np.array_equal(other.to_numpy(), results[0].to_numpy(), equal_nan=True)):
                        problems.append("the quick way and the plain way of adding up a bar give different digits for `%s`" % how)
                if how == "sum":
                    theirs = own.sum(min_count=1)
                elif how == "mean":
                    theirs = own.mean().mask(own.max() == own.min(), own.max())
                else:
                    theirs = own.std()
                ours = results[1]
                if not ours.index.equals(theirs.index):
                    problems.append("the bars of `%s` are not the bars pandas makes" % how)
                    continue
                a, b = ours.to_numpy(), theirs.to_numpy()
                same = (a == b) | ((a != a) & (b != b))
                with np.errstate(all="ignore"):
                    near = same | (np.abs(a - b) <= 1e-9 * largest)
                bars += len(a)
                differ += int((~same).sum())
                if not near.all():
                    problems.append("a `%s` of a bar is %r here and %r in pandas" % (how, float(a[~near][0]), float(b[~near][0])))
                elif old_pandas and not same.all():
                    problems.append("a `%s` of a bar is %r here and %r in pandas %s, which adds up as the runtime does"
                                    % (how, float(a[~same][0]), float(b[~same][0]), pd.__version__))
    finally:
        hto_rt.ONE_AT_A_TIME_BELOW = kept
    rows = [(BASE + (k + 1) * 10**6, v) for k, v in enumerate(TEN_ROWS)]
    for later in (1.0, eval_ref.NAN):
        got = float(hto_rt.bar(to_series(rows + [(BASE + 5 * 10**9, later)]), pd.Timedelta("2s"), "sum").iloc[0])
        if got != TEN_ROWS_SUM:
            problems.append("ten rows come to %r with a later value of %r, and should come to %r" % (got, later, TEN_ROWS_SUM))
    for problem in problems[:10]:
        print("bars added up here: " + problem)
    if problems:
        return None
    if differ:
        return ("the runtime adds up %d bars by itself, the same digits by its quick way and its plain way; pandas %s makes "
                "%d of them differ in their last digits, which is why" % (bars, pd.__version__, differ))
    return ("the runtime adds up %d bars by itself, the same digits by its quick way and its plain way, and the same digits "
            "as pandas %s" % (bars, pd.__version__))


GAP_LATER = """input a : Stream[event, lag 0ms]
input b : Stream[bar 1s, lag 0ms]
input p : Panel[event, lag 0ms]
feature bar_sum = bar(a, 2s, sum)
feature bar_mean = bar(a, 2s, mean)
feature bar_std = bar(a, 2s, std)
feature bar_rest = bar(a, 2s, max) + bar(a, 2s, min) + bar(a, 2s, first) + bar(a, 2s, last) + bar(a, 2s, count)
feature roll_sum = rolling(a, 3s, trailing, sum)
feature roll_mean = rolling(a, 3s, trailing, mean)
feature roll_std = rolling(a, 3s, trailing, std)
feature z = zscore(a, expanding)
feature scaled = minmax(a, expanding)
feature joined = asof(b, a)
feature filled = fill(b, 0) + fill(rolling(b, 5s, trailing, mean, 2), 0)
let q = bar(p, 1s, sum)
feature each_sum = bar(p, 2s, sum)
feature each_mean = bar(p, 2s, mean)
feature each_std = bar(p, 2s, std)
feature each_roll = rolling(p, 3s, trailing, mean)
feature group_sum = across(q, present(q), sum)
feature group_mean = across(q, present(q), mean)
feature group_z = across(q, present(q), zscore)
feature group_demean = across(q, present(q), demean)
feature group_rank = across(q, present(q), rank)
"""


def check_a_gap_later_changes_nothing(tmp):
    """A missing value after the cut, in data that has none before it.

    The random programs change the data after a cut, and a missing value
    is among the changes. But their data usually has a missing value
    before the cut as well, and then this case never comes up: a library
    that takes one road when a column has no missing value anywhere and
    another when it has one. pandas 3.1.1 does that in a grouped sum, and
    the two roads round differently. Here the first data set has no
    missing value at all, the second differs only in having some after
    the cut, and every row of every feature at or before the cut must be
    the same to the last digit.
    """
    code, message = compile_program(GAP_LATER, tmp)
    if code is None:
        print("htoc refused a program it should compile:\n%s\n%s" % (GAP_LATER, message))
        return False
    decls = eval_ref.parse(GAP_LATER)
    cut = BASE + 30 * 10**9
    for seed in range(12):
        rng = random.Random(1000 + seed)

        def events(count):
            stamps = sorted(rng.sample(range(1, 60_000), count))
            return [(BASE + ms * 10**6, round(rng.gauss(0, 1) * 10.0 ** rng.randint(-2, 3), 3)) for ms in stamps]

        data = {
            "a": events(600),
            "b": [(BASE + k * 10**9, round(rng.gauss(0, 5), 2)) for k in range(1, 61)],
            "p": eval_ref.Panel(**{name: events(rng.randint(150, 400)) for name in ("A", "B", "C", "D", "E")}),
        }

        def with_gaps(rows):
            # The last row keeps its value, so that every series ends where it did.
            return [(t, eval_ref.NAN if t > cut and k < len(rows) - 1 and rng.random() < 0.3 else v)
                    for k, (t, v) in enumerate(rows)]

        other = {
            "a": with_gaps(data["a"]),
            "b": with_gaps(data["b"]),
            "p": eval_ref.Panel(**{name: with_gaps(rows) for name, rows in data["p"].items()}),
        }
        first, second = run_generated(code, decls, data)[0], run_generated(code, decls, other)[0]
        changed = 0
        for name in sorted(set(first) | set(second)):
            rows_a = [(t, v) for t, v in first.get(name, []) if t <= cut]
            rows_b = [(t, v) for t, v in second.get(name, []) if t <= cut]
            if not same_stream(rows_a, rows_b, exact=True):
                moved = [(t, x, y) for (t, x), (_, y) in zip(rows_a, rows_b) if not (x == y or (x != x and y != y))]
                print("THE FUTURE LEAKED into `%s` through a missing value after the cut, in data with none before it" % name)
                if moved:
                    print("  at %d ns it is %r without the later gaps and %r with them" % moved[0])
                return False
            changed += not same_stream(first.get(name, []), second.get(name, []), exact=True)
        if not changed:
            print("the gaps after the cut changed no output at all, so this test shows nothing")
            return False
    return True


def check_level_stocks(tmp):
    """Stocks that are level with one another, compared exactly.

    Three stocks at 0.1 have a mean of exactly 0.1. Added up and divided
    by three in floating point they do not: the sum is
    0.30000000000000004. So this is the case where a group mean left to
    rounding shows, and where a spread that should be zero comes out as
    about 1e-17 and a z-score divides by it.
    """
    src = ("input p : Panel[bar 1s, lag 0ms]\nfeature d = across(p, present(p), demean)\n"
           "feature z = across(p, present(p), zscore)\nfeature r = across(p, present(p), rank)\n"
           "feature m = across(p, present(p), mean)\nfeature s = across(p, top(p, 2), sum)\n"
           "feature c = across(p, top(p, 2), count)\n")
    t0, t1, t2, t3 = (BASE + k * 10**9 for k in range(4))
    nan = eval_ref.NAN
    data = {"p": eval_ref.Panel(
        A=[(t0, 0.1), (t1, 0.1), (t2, 0.7), (t3, nan)],
        B=[(t0, 0.1), (t1, 0.1), (t3, nan)],
        C=[(t0, 0.1), (t1, 0.3)],
    )}
    result = compiled_outputs(tmp, src, data)
    if result is None:
        return False
    got = result[0]
    want = {
        # At t0 all three are level. At t1 A and B are level below C. At t2
        # A is alone. At t3 A and B have rows with no value, so nobody is
        # in the group.
        "d[A]": [(t0, 0.0), (t1, 0.1 - (0.1 + 0.1 + 0.3) / 3), (t2, 0.0), (t3, nan)],
        "d[C]": [(t0, 0.0), (t1, 0.3 - (0.1 + 0.1 + 0.3) / 3)],
        "z[A]": [(t0, nan), (t1, None), (t2, nan), (t3, nan)],
        "z[B]": [(t0, nan), (t1, None), (t3, nan)],
        "r[A]": [(t0, 0.5), (t1, 0.25), (t2, 0.5), (t3, nan)],
        "r[B]": [(t0, 0.5), (t1, 0.25), (t3, nan)],
        "r[C]": [(t0, 0.5), (t1, 1.0)],
        "m": [(t0, 0.1), (t1, None), (t2, 0.7), (t3, nan)],
        # The two largest: level stocks go in order of name, so A and B at
        # t0, and C and A at t1.
        "s": [(t0, 0.1 + 0.1), (t1, 0.3 + 0.1), (t2, 0.7), (t3, nan)],
        "c": [(t0, 2.0), (t1, 2.0), (t2, 1.0), (t3, 0.0)],
    }
    problems = []
    for name, rows in want.items():
        have = got.get(name, [])
        if [t for t, _ in have] != [t for t, _ in rows]:
            problems.append("`%s` has rows %s" % (name, show(have)))
            continue
        for (t, x), (_, y) in zip(have, rows):
            if y is None:
                continue  # not a round number: left to the comparison with the reference
            exact = (x != x and y != y) or x == y
            near = y == y and x == x and abs(x - y) < 1e-12
            if not (exact or (near and name[0] in "ds" and y != 0.0)):
                problems.append("`%s` at %ds is %r and should be %r" % (name, (t - BASE) // 10**9, x, y))
    for problem in problems:
        print("level stocks: " + problem)
    return not problems


def check_panel_inputs(tmp):
    """Generated code must turn away a panel or a universe that is not
    what its declaration says."""
    src = "input p : Panel[bar 1s, lag 0ms]\ninput u : Universe[bar 1s, lag 0ms]\nfeature f = across(p, u, count)\n"
    code, message = compile_program(src, tmp)
    if code is None:
        print("htoc refused a three-line program:\n" + message)
        return False
    namespace = {}
    exec(compile(code, "generated.py", "exec"), namespace)
    run = namespace["run"]
    on = to_series([(BASE, 1.0), (BASE + 10**9, 2.0)])
    off = to_series([(BASE, 1.0), (BASE + 10**9 + 1, 2.0)])
    members = to_stamps([BASE, BASE + 10**9])
    problems = []
    result = run({"B": on, "A": on}, {"A": members})["features"]["f"]
    if from_series(result) != [(BASE, 1.0), (BASE + 10**9, 1.0)]:
        problems.append("two stocks with one of them a member give %r" % from_series(result))
    for what, kind, action in [
        ("a panel that is a Series", TypeError, lambda: run(on, {"A": members})),
        ("a panel with no symbols", ValueError, lambda: run({}, {"A": members})),
        ("a panel with a symbol that is not a string", TypeError, lambda: run({1: on}, {"A": members})),
        ("a panel with a symbol off the grid", ValueError, lambda: run({"A": off}, {"A": members})),
        ("a universe that is a list", TypeError, lambda: run({"A": on}, ["A"])),
        ("a universe whose bars are a Series", TypeError, lambda: run({"A": on}, {"A": on})),
        ("a universe with a bar off the grid", ValueError,
         lambda: run({"A": on}, {"A": to_stamps([BASE + 1])})),
        ("a universe with bars out of order", ValueError,
         lambda: run({"A": on}, {"A": to_stamps([BASE + 10**9, BASE])})),
    ]:
        if not raises(kind, action):
            problems.append(what + " is accepted")
    for problem in problems:
        print("panel inputs: " + problem)
    return not problems


# --- the two questions ---


def check_values(src, code, decls, data, panels=False):
    """Question 1. Returns (ok, outputs or None, rows compared)."""
    eval_ref.made_infinity = False
    try:
        want_groups = eval_ref.run(decls, data)
    except ZeroDivisionError:
        try:
            run_generated(code, decls, data)[0]
        except ZeroDivisionError:
            return True, None, 0  # both refuse to divide a constant by zero
        print("the reference divides a constant by zero and the generated code does not")
        return False, None, 0
    want = flatten(dict(want_groups["features"], **want_groups["labels"]))
    got, got_groups = run_generated(code, decls, data)
    want_names = (list(want_groups["features"]), list(want_groups["labels"]))
    if got_groups != want_names:
        print("the generated code returns %s as (features, labels), and the program declares %s"
              % (got_groups, want_names))
        return False, None, 0
    if has_infinity(want):
        return True, None, 0  # a division by zero in the data: pandas windows go their own way
    if panels and eval_ref.made_infinity:
        # The same, where the infinite value was used up inside an expression
        # and is not in any output. Stocks that are level with one another
        # make exact zeros, so a program that divides by a comparison meets
        # this often. Left as it was for single streams, where it is rare.
        return True, None, 0
    rows = 0
    for name in sorted(set(want) | set(got)):
        got_rows, want_rows = got.get(name, []), want.get(name, [])
        if not same_stream(got_rows, want_rows, exact=False):
            print("VALUES DIFFER for `%s`" % name)
            print("  generated: " + show(got_rows))
            print("  reference: " + show(want_rows))
            for (t, x), (u, y) in zip(got_rows, want_rows):
                if t != u or not close(x, y):
                    print("  first difference: generated %d: %r, reference %d: %r" % (t - BASE, x, u - BASE, y))
                    break
            return False, None, 0
        rows += len(want[name])
    return True, got, rows


def check_non_interference(rng, src, code, decls, data, got, lags, cut):
    """Question 2. Returns (ok, rows compared, outputs that changed after the
    cut, late outputs, late outputs whose leak showed when treated as safe)."""
    other = changed_after(rng, decls, data, cut)
    again = run_generated(code, decls, other)[0]
    rows, moved, late, late_shown = 0, 0, 0, 0
    for name in sorted(set(got) | set(again)):
        lag = lags.get(output_of(name))
        if lag is None:
            continue  # future: the checker promised nothing
        rows_a, rows_b = got.get(name, []), again.get(name, [])
        before_a = [(t, v) for t, v in rows_a if t + lag <= cut]
        before_b = [(t, v) for t, v in rows_b if t + lag <= cut]
        if not same_stream(before_a, before_b, exact=True):
            print("THE FUTURE LEAKED into `%s`, which has lag %d ns" % (name, lag))
            print("  the two data sets agree on every input row available by the cut,")
            print("  and these rows of the output, all at or before the cut, differ:")
            print("  first run : " + show(before_a))
            print("  second run: " + show(before_b))
            return False, 0, 0, 0, 0
        rows += len(before_a)
        if not same_stream(rows_a, rows_b, exact=True):
            moved += 1
        if lag > 0:
            # Testing the test: pretend this late output is a feature.
            late += 1
            as_if_safe_a = [(t, v) for t, v in rows_a if t <= cut]
            as_if_safe_b = [(t, v) for t, v in rows_b if t <= cut]
            if not same_stream(as_if_safe_a, as_if_safe_b, exact=True):
                late_shown += 1
    return True, rows, moved, late, late_shown


def run_programs(rng, tmp, seed, fixed_programs, count, panels):
    """Both questions for each fixed program on five data sets and then
    for `count` random programs. With `panels` the random programs are
    the ones that hold a panel. Returns the totals, or None after
    printing the first failure.

    A data set that gives an output too long for the reference is set
    aside. For a random program the program goes with it. A fixed program
    is given another data set, and another, until it has been through
    five: it was written to test something, and a draw of data must not
    be able to leave that untested."""
    t = dict(count=0, value_rows=0, cut_rows=0, outputs_moved=0, outputs_checked=0,
             late_total=0, late_caught=0, skipped_long=0)
    done = 0
    # Each fixed program is run on several data sets, then the random programs follow.
    fixed = [src for src in fixed_programs for _ in range(5)]
    count += len(fixed)
    t["count"] = count
    set_aside = 0  # data sets drawn for the fixed program in hand that were too long
    while done < count:
        from_fixed = bool(fixed)
        if from_fixed:
            src = fixed[-1]
            if set_aside > TRIES_FOR_FIXED:
                print("a fixed program gives too many rows for the reference on %d data sets in a row:\n%s"
                      % (set_aside, src))
                return None
        else:
            src = diff_check.random_program(rng, panels=panels)
            if panels and "Panel[" not in src:
                continue
            if "9223372036" in src:
                continue  # a shift that far leaves the range of pandas timestamps
            src = lets_to_labels(src)
            if src is None:
                continue  # the type checker rejects it: nothing to run
        decls = eval_ref.parse(src)
        if not any(d["word"] in ("feature", "label") for d in decls):
            if from_fixed:
                print("a fixed program has no feature and no label:\n%s" % src)
                return None
            continue
        code, message = compile_program(src, tmp)
        if code is None:
            print("htoc refused a program the checker accepts:\n%s\n%s" % (src, message))
            return None
        cut = random_cut(rng)
        data = random_inputs(rng, decls, cut)
        try:
            long = too_long(run_generated(code, decls, data)[0])
        except hto_rt.TooManyBars:
            long = True
        except ZeroDivisionError:
            long = False  # a constant divided by zero: the value check below handles it
        if long and from_fixed:
            set_aside += 1
            continue
        if long:
            t["skipped_long"] += 1
            continue
        try:
            ok, got, rows = check_values(src, code, decls, data, panels)
            if ok and got is not None:
                t["value_rows"] += rows
                lags = checked_lags(src, tmp)
                ok, rows, moved, late, shown = check_non_interference(
                    rng, src, code, decls, data, got, lags, cut
                )
                t["cut_rows"] += rows
                t["outputs_moved"] += moved
                t["outputs_checked"] += len(got)
                t["late_total"] += late
                t["late_caught"] += shown
        except Exception:
            print("the generated code raised an error on this program:")
            print(src)
            print(code)
            raise
        if not ok:
            print("--- program (seed %d):\n%s" % (seed, src))
            print("--- generated Python:\n%s" % code)
            return None
        done += 1
        if from_fixed:
            fixed.pop()
            set_aside = 0
    return t


def main():
    # Where the data divides by zero, a mean across stocks can meet plus
    # and minus infinity together, and numpy says so on every such bar.
    # Those data sets are found and set aside by `check_values`, so the
    # warning adds nothing here.
    warnings.filterwarnings("ignore", message="invalid value encountered in reduce", category=RuntimeWarning)
    count = int(sys.argv[1]) if len(sys.argv) > 1 else 300
    seed = int(sys.argv[2]) if len(sys.argv) > 2 else 0
    if not os.path.exists(HTOC):
        print("htoc is not built. Run `dune build` first.")
        return 2

    if not check_runtime():
        return 1
    if not check_infinite_windows():
        return 1
    added_up = check_bars_are_added_up_here()
    if added_up is None:
        return 1

    requested = count
    with tempfile.TemporaryDirectory() as tmp:
        if not check_grid_is_enforced(tmp):
            return 1
        if not check_constant_windows(tmp):
            return 1
        if not check_fill_keeps_to_the_past(tmp):
            return 1
        if not check_min_count_counts_values(tmp):
            return 1
        if not check_fill_from_a_late_stream(tmp):
            return 1
        if not check_panel_inputs(tmp):
            return 1
        if not check_stocks_that_come_and_go(tmp):
            return 1
        if not check_a_stream_that_stops(tmp):
            return 1
        if not check_level_stocks(tmp):
            return 1
        if not check_a_panel_reads_a_stream(tmp):
            return 1
        if not check_minmax_by_hand(tmp):
            return 1
        if not check_a_gap_later_changes_nothing(tmp):
            return 1
        # One stream at a time, exactly as before many stocks existed: the
        # same generator settings and the same random numbers.
        streams = run_programs(random.Random(seed), tmp, seed, FIXED, requested, panels=False)
        if streams is None:
            return 1
        # Then programs with a panel in them, from random numbers of their own.
        many = run_programs(
            random.Random(1_000_003 * (seed + 1)), tmp, seed, FIXED_PANELS, requested // 2, panels=True
        )
        if many is None:
            return 1

    late_total = late_caught = 0
    for what, t in (("fixed and random programs", streams), ("fixed and random programs with a panel", many)):
        print(
            "generated code agrees with the reference on %d %s, seed %d: %d rows of "
            "values compared; with the future changed, %d rows before the cut stayed identical "
            "while %d of %d outputs changed after it; treated as features, %d of %d late outputs "
            "showed their leak (%d programs skipped: too many rows for the reference)"
            % (t["count"], what, seed, t["value_rows"], t["cut_rows"], t["outputs_moved"],
               t["outputs_checked"], t["late_caught"], t["late_total"], t["skipped_long"])
        )
        late_total += t["late_total"]
        late_caught += t["late_caught"]
    if late_total >= 20 and late_caught == 0:
        print("no late output ever showed its leak, so the leak detector is not working")
        return 1
    print(added_up)
    return 0


if __name__ == "__main__":
    sys.exit(main())
