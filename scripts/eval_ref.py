#!/usr/bin/env python3
"""A reference interpreter for Hitherto programs, with no pandas in it.

It runs a program directly from the definitions of the operations, on
plain Python lists, one row at a time. It is slow and obvious on
purpose. scripts/diff_emit.py compares what it computes with what the
generated pandas computes on the same data.

A stream is a list of (timestamp, value) pairs in increasing order of
timestamp, with no timestamp repeated. A timestamp is a whole number of
nanoseconds. A value is a float, and a missing value is NaN.

Definitions, for a stream s:
    a + b, and - * /      one row for every timestamp either side has; a side with
                          no row there counts as missing, and missing gives missing
    s + number            the same rows as s
    shift(s, d)           every row moves later by d
    lead(s, d)            every row moves earlier by d
    rolling(s, w, trailing, f)   at each row t of s, f over the rows of s in (t - w, t]
    rolling(s, w, centred, f)    at each row t of s, f over the rows in (t - w/2, t + w/2]
    bar(s, d, f)          one row at every whole multiple T of d, from the bar holding the
                          first row of s to the bar holding the last: f over the rows of
                          s in (T - d, T]
    bar(s, d, f, at_start)   the same bars, each stamped T - d instead of T
    asof(a, b)            at each row t of a, the value of the latest row of b at or before t
    asof(a, b, forward)   at each row t of a, the value of the first row of b at or after t
    zscore(s, expanding)  at each row, (value - mean) / std over the rows up to and including it
    zscore(s, full_sample)   the same with the mean and std of every row
    minmax(s, expanding)  at each row, (value - min) / (max - min) over the rows up to and including it
    minmax(s, full_sample)   the same with the min and max of every row
    fill(s, x)            the rows of s, with x wherever the value is missing
    fill(s, b)            the rows of s; where the value is missing, the value b has at
                          that timestamp, and missing if b has no row there
    rolling(s, w, mode, f, n)   the same window, and missing unless it holds at least n
                          values that are present; this holds for `count` as well
    paired(a, b, w, mode, f)   one row for every timestamp a or b has, as for a + b; at
                          each, f over the pairs (a, b) in the same window as `rolling`,
                          counting only timestamps at which both have a value:
                          cov    the sum of (a - mean a)(b - mean b), over one less than
                                 the number of pairs
                          beta   that sum over the sum of (b - mean b) squared, missing
                                 if that is zero
                          corr   that sum over the square root of the product of the two
                                 sums of squares, missing if either is zero, and held to
                                 between -1 and 1; exactly 1 or -1 for two pairs
                          Missing with fewer than two pairs, and where a pair in the
                          window has an infinite value
    paired(a, b, w, mode, f, n)  the same, and missing with fewer than n pairs

An aggregation ignores missing values. With none present it gives
missing, except `count`, which gives zero. The standard deviation
divides by one less than the number of values, and is missing for fewer
than two.

Values that are all the same have exactly that value as their mean and
exactly zero as their standard deviation. Without that rule, rounding
in the sum can leave a spread of about 1e-16, and a z-score divides by
it.

Many stocks. A panel is a `Panel`, a dict from symbol to stream. A
symbol with no rows and a symbol that is not there are the same thing:
nothing below can tell them apart. A universe is a `Universe`, a dict
from symbol to the sorted list of bar timestamps at which that symbol
is a member.

    f(p), p a panel       f applied to each symbol's stream by itself, for every
                          function above that takes one stream, except `bar`
    bar(s, d, f), s a stream made from a panel, as by `across`
                          the bars of s, carried on to the bar holding the moment s
                          can reach
    bar(p, d, f)          for each symbol, one row at every whole multiple of d from
                          the bar holding that symbol's first row to the bar holding
                          the moment p can reach, which is defined just below. Where
                          a symbol's own rows stop is therefore not visible in its
                          bars, and neither is where the panel's rows stop
    two panels            symbol by symbol; a symbol only one side has counts as
                          having no rows on the other
    a stream and a panel  for each symbol of the panel, the stream is first cut to
                          start at that symbol's first row, and then the two are
                          combined as two streams. So a symbol has no rows from
                          before it first appeared. The one exception is a stream
                          standing second in `asof` or `fill`: there the panel gives
                          every row and the stream is only read, so it is not cut,
                          and `asof(p, x)` can read what x said before the symbol's
                          first row
    shift(u, d), lead(u, d), u a universe    every membership moves later, or earlier, by d
    present(p)            symbol k is a member at t when p has a value for k at t
    top(p, n)             at each t, the n symbols with the largest values of p at t.
                          Equal values go to the symbol whose name sorts first. A
                          symbol with no value at t is never chosen
    ever(p)               every symbol with a value anywhere in p is a member at
                          every timestamp that any symbol of p has a row
    across(p, u, MODE)    at each t, the group is the symbols that are members of u
                          at t and have a value in p at t.
        rank, demean, zscore   a panel with the rows of p. For a symbol in the group,
                          its value compared with the group's: `demean` is the value
                          less the group mean, `zscore` that over the group's standard
                          deviation, `rank` its position from 0 for the smallest to 1
                          for the largest, equal values sharing the mean of their
                          positions, and 0.5 for a group of one. Missing for a symbol
                          that is not in the group
        mean, sum, count  a stream with one row at every timestamp that any symbol
                          of p has a row: that aggregation over the group's values

The moment a stream or panel can reach is worked out from the program
and one fact about the data: the end of the sample, which is the latest
timestamp of any row of any stream or panel input.
    an input              the end of the sample
    shift(s, d), lead(s, d)    that of s, plus d or minus d
    bar(s, d, f)          the stamp of the bar that holds the moment s can reach
    a + b, and - * /      the later of the two
    asof(a, b), fill(a, b)     that of a, whose rows the result has
    across(p, u, MODE)    that of p
    anything else of one series    that of the series
No row of the series is later than this, and it does not depend on any
row at all beyond the one that ends the sample.
"""

import math
import os
import sys

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))  # for the `hitherto` package

from hitherto import parser as parser_ref  # noqa: E402

NAN = float("nan")


class Unsupported(Exception):
    """The program uses something this interpreter does not cover yet."""


def missing(v):
    return v != v


# Set whenever a division by zero has made an infinite value. A caller
# that wants to know clears it first. scripts/diff_emit.py uses it to set
# aside data on which pandas and this interpreter are known to part ways.
made_infinity = False


def divide(a, b):
    """Division the way floating point defines it, which is what pandas does."""
    global made_infinity
    if b == 0:
        if a == 0 or missing(a):
            return NAN
        made_infinity = True
        return math.copysign(math.inf, a) * math.copysign(1.0, b)
    return a / b


def apply_op(op, a, b):
    if missing(a) or missing(b):
        return NAN
    if op == "+":
        return a + b
    if op == "-":
        return a - b
    if op == "*":
        return a * b
    return divide(a, b)


def total(values):
    """An exact sum. Infinities of both signs have no sum, so that is missing."""
    try:
        return math.fsum(values)
    except (ValueError, OverflowError):
        return NAN


def is_stream(value):
    return isinstance(value, list)


class Panel(dict):
    """{symbol: stream}"""


class Universe(dict):
    """{symbol: sorted list of the bar timestamps at which it is a member}"""


def each(value, f):
    """f on a stream, or on every symbol's stream of a panel."""
    if isinstance(value, Panel):
        return Panel((k, f(value[k])) for k in sorted(value))
    return f(value)


def since(stream, other):
    """The rows of `stream` from the first row of `other` onward."""
    if not other:
        return []
    start = other[0][0]
    return [(t, v) for t, v in stream if t >= start]


def pair(a, b, f, reads=False):
    """f on two streams, or symbol by symbol when either side is a panel.
    A side that is a number is handed to f as it is. `reads` says that f
    takes its rows from the first side and only looks things up in the
    second, so a stream standing second is not cut."""
    a_panel, b_panel = isinstance(a, Panel), isinstance(b, Panel)
    if a_panel and b_panel:
        return Panel((k, f(a.get(k, []), b.get(k, []))) for k in sorted(set(a) | set(b)))
    if a_panel:
        cut = is_stream(b) and not reads
        return Panel((k, f(a[k], since(b, a[k]) if cut else b)) for k in sorted(a))
    if b_panel:
        return Panel((k, f(since(a, b[k]) if is_stream(a) else a, b[k])) for k in sorted(b))
    return f(a, b)


def arithmetic(op, left, right):
    if not is_stream(left) and not is_stream(right):
        if op == "/" and right == 0:
            raise ZeroDivisionError("a constant divided by zero")
        return apply_op(op, left, right)
    if not is_stream(right):
        return [(t, apply_op(op, v, right)) for t, v in left]
    if not is_stream(left):
        return [(t, apply_op(op, left, v)) for t, v in right]
    a, b = dict(left), dict(right)
    stamps = sorted(set(a) | set(b))
    return [(t, apply_op(op, a.get(t, NAN), b.get(t, NAN))) for t in stamps]


def aggregate(how, values):
    present = [v for v in values if not missing(v)]
    if how == "count":
        return float(len(present))
    if not present:
        return NAN
    if how == "sum":
        return total(present)
    if min(present) == max(present) and how in ("mean", "std"):
        # All the same: the mean is that value and the spread is zero, exactly.
        if how == "mean":
            return present[0]
        return 0.0 if len(present) > 1 else NAN
    if how == "mean":
        return total(present) / len(present)
    if how == "min":
        return min(present)
    if how == "max":
        return max(present)
    if how == "first":
        return present[0]
    if how == "last":
        return present[-1]
    if how == "std":
        if len(present) < 2:
            return NAN
        mean = total(present) / len(present)
        if missing(mean) or math.isinf(mean):
            return NAN
        return math.sqrt(total((v - mean) ** 2 for v in present) / (len(present) - 1))
    raise Unsupported("aggregation " + how)


def rolling(stream, window, mode, how, least=None):
    out = []
    for t, _ in stream:
        if mode == "trailing":
            inside = [v for u, v in stream if t - window < u <= t]
        else:
            # Half a window can be half a nanosecond, so compare doubled.
            inside = [v for u, v in stream if -window < 2 * (u - t) <= window]
        present = sum(1 for v in inside if not missing(v))
        enough = least is None or present >= least
        out.append((t, aggregate(how, inside) if enough else NAN))
    return out


def deviations(values):
    """Each value less the mean, exactly zero when all are the same."""
    if min(values) == max(values):
        return [0.0] * len(values)
    mean = total(values) / len(values)
    return [v - mean for v in values]


def paired(a, b, window, mode, how, least=None):
    left, right = dict(a), dict(b)
    stamps = sorted(set(left) | set(right))
    rows = [(t, left.get(t, NAN), right.get(t, NAN)) for t in stamps]
    out = []
    for t in stamps:
        if mode == "trailing":
            inside = [(x, y) for u, x, y in rows if t - window < u <= t]
        else:
            inside = [(x, y) for u, x, y in rows if -window < 2 * (u - t) <= window]
        pairs = [(x, y) for x, y in inside if not missing(x) and not missing(y)]
        n = len(pairs)
        if n < 2 or (least is not None and n < least) or any(
                math.isinf(x) or math.isinf(y) for x, y in pairs):
            out.append((t, NAN))
            continue
        dx = deviations([x for x, _ in pairs])
        dy = deviations([y for _, y in pairs])
        cxy = total(u * v for u, v in zip(dx, dy))
        cxx = total(u * u for u in dx)
        cyy = total(v * v for v in dy)
        if how == "cov":
            value = cxy / (n - 1)
        elif how == "beta":
            value = cxy / cyy if cyy > 0 else NAN
        elif cxx > 0 and cyy > 0 and n == 2:
            value = math.copysign(1.0, cxy)  # two points lie on a line
        elif cxx > 0 and cyy > 0:
            value = min(1.0, max(-1.0, cxy / math.sqrt(cxx * cyy)))
        else:
            value = NAN
        out.append((t, value))
    return out


def bar(stream, width, how, at_start, until=None):
    """`until` is the time of the last row the bars must reach. For one
    stream that is its own last row. For a symbol of a panel it is the
    last row of the whole panel."""
    if not stream:
        return []
    # The bar that holds a row at u ends at the first whole multiple of
    # the width at or after u.
    end_of = lambda u: -(-u // width) * width  # noqa: E731
    first = end_of(stream[0][0])
    last = end_of(stream[-1][0] if until is None else until)
    out = []
    end = first
    while end <= last:
        inside = [v for u, v in stream if end - width < u <= end]
        out.append((end - width if at_start else end, aggregate(how, inside)))
        end += width
    return out


def bar_panel(panel, width, how, at_start, until):
    if until is None:
        return Panel((k, []) for k in sorted(panel))
    for k, stream in panel.items():
        assert not stream or stream[-1][0] <= until, "a row of %r lies past what its panel can reach" % k
    return each(panel, lambda stream: bar(stream, width, how, at_start, until=until))


def asof(a, b, forward):
    out = []
    for t, _ in a:
        if forward:
            later = [v for u, v in b if u >= t]
            out.append((t, later[0] if later else NAN))
        else:
            earlier = [v for u, v in b if u <= t]
            out.append((t, earlier[-1] if earlier else NAN))
    return out


def zscore(stream, mode):
    out = []
    for i, (t, v) in enumerate(stream):
        seen = stream if mode == "full_sample" else stream[: i + 1]
        values = [x for _, x in seen]
        mean, std = aggregate("mean", values), aggregate("std", values)
        out.append((t, apply_op("/", apply_op("-", v, mean), std)))
    return out


def minmax(stream, mode):
    out = []
    for i, (t, v) in enumerate(stream):
        seen = stream if mode == "full_sample" else stream[: i + 1]
        present = [x for _, x in seen if x == x]
        if v != v or not present or min(present) == max(present):
            out.append((t, NAN))
        else:
            out.append((t, (v - min(present)) / (max(present) - min(present))))
    return out


def ewm(stream, halflife_ns, how):
    ln2_over_h = math.log(2.0) / float(halflife_ns)
    out = []
    for i, (t, _) in enumerate(stream):
        pts = [(u, x) for u, x in stream[: i + 1] if not missing(x)]
        if not pts:
            out.append((t, NAN))
            continue
        vals = [x for _, x in pts]
        if min(vals) == max(vals):
            if how == "mean":
                out.append((t, vals[0]))
            else:
                out.append((t, 0.0 if len(vals) >= 2 else NAN))
            continue
        ws = [math.exp(-ln2_over_h * float(t - u)) for u, _ in pts]
        w_sum = math.fsum(ws)
        mu = math.fsum(w * x for w, x in zip(ws, vals)) / w_sum
        if how == "mean":
            out.append((t, mu))
        elif len(vals) < 2:
            out.append((t, NAN))
        else:
            w2_sum = math.fsum(w * w for w in ws)
            denom = w_sum - (w2_sum / w_sum)
            if denom <= 0.0:
                out.append((t, NAN))
            else:
                m2 = math.fsum(w * (x - mu) ** 2 for w, x in zip(ws, vals))
                out.append((t, math.sqrt(max(0.0, m2 / denom))))
    return out


def fill(stream, other):
    if is_stream(other):
        there = dict(other)
        return [(t, there.get(t, NAN) if v != v else v) for t, v in stream]
    return [(t, other if v != v else v) for t, v in stream]


def all_stamps(panel):
    """Every timestamp at which any symbol of the panel has a row, in order."""
    return sorted({t for stream in panel.values() for t, _ in stream})


def present(panel):
    return Universe((k, [t for t, v in panel[k] if not missing(v)]) for k in sorted(panel))


def ever(panel):
    stamps = all_stamps(panel)
    return Universe(
        (k, list(stamps) if any(not missing(v) for _, v in panel[k]) else [])
        for k in sorted(panel)
    )


def top(panel, n):
    chosen = dict((k, []) for k in sorted(panel))
    rows = dict((k, dict(panel[k])) for k in panel)
    for t in all_stamps(panel):
        here = [(rows[k][t], k) for k in sorted(panel) if t in rows[k] and not missing(rows[k][t])]
        here.sort(key=lambda pair: pair[1])  # by name first, so equal values keep name order
        here.sort(key=lambda pair: pair[0], reverse=True)  # a stable sort, largest first
        for _, k in here[:n]:
            chosen[k].append(t)
    return Universe(chosen)


def across(panel, universe, how):
    rows = dict((k, dict(panel[k])) for k in panel)
    member = dict((k, set(universe.get(k, ()))) for k in panel)
    per_symbol = dict((k, {}) for k in panel)
    per_stamp = []
    for t in all_stamps(panel):
        group = [
            (k, rows[k][t])
            for k in sorted(panel)
            if t in member[k] and t in rows[k] and not missing(rows[k][t])
        ]
        values = [v for _, v in group]
        if how in ("mean", "sum", "count"):
            per_stamp.append((t, aggregate(how, values)))
            continue
        if how == "rank":
            n = len(values)
            for k, v in group:
                below = sum(1 for x in values if x < v)
                level = sum(1 for x in values if x == v)
                position = below + (level + 1) / 2  # 1 for the smallest, shared when equal
                per_symbol[k][t] = 0.5 if n == 1 else (position - 1) / (n - 1)
            continue
        mean = aggregate("mean", values)
        spread = aggregate("std", values) if how == "zscore" else None
        for k, v in group:
            off = apply_op("-", v, mean)
            per_symbol[k][t] = off if how == "demean" else apply_op("/", off, spread)
    if how in ("mean", "sum", "count"):
        return per_stamp
    return Panel(
        (k, [(t, per_symbol[k].get(t, NAN)) for t, _ in panel[k]]) for k in sorted(panel)
    )


def reach(reaches, durations, node):
    """The moment the rows of an expression can reach, or None if it has
    no rows to speak of: a number, a universe, or a sample with no rows.
    `reaches` holds the answer for every name so far."""
    if node.kind == "var":
        return reaches.get(node.text)
    if node.kind == "neg":
        return reach(reaches, durations, node.children[0])
    if node.kind == "binop":
        sides = [reach(reaches, durations, child) for child in node.children]
        sides = [side for side in sides if side is not None]
        return max(sides) if sides else None
    if node.kind == "call":
        name, args = node.text, node.children
        if name in ("present", "top", "ever"):
            return None
        if name == "paired":  # the rows of a + b
            sides = [reach(reaches, durations, child) for child in args[:2]]
            sides = [side for side in sides if side is not None]
            return max(sides) if sides else None
        first = reach(reaches, durations, args[0])
        if first is None:
            return None
        if name == "shift":
            return first + duration_of(durations, args[1])
        if name == "lead":
            return first - duration_of(durations, args[1])
        if name == "bar":
            width = duration_of(durations, args[1])
            stamp = -(-first // width) * width
            return stamp - width if len(args) == 4 and args[3].text == "at_start" else stamp
        return first  # rolling, zscore, asof, fill, across
    return None


def from_panel(names, node):
    """Whether any row of an expression comes from a panel: a panel does,
    a stream made from one by `across` does, and so does anything built
    on either. `names` holds the names so far for which it is so."""
    if node.kind == "var":
        return node.text in names
    if node.kind == "neg":
        return from_panel(names, node.children[0])
    if node.kind == "binop":
        return any(from_panel(names, child) for child in node.children)
    if node.kind == "call" and node.text == "paired":
        return any(from_panel(names, child) for child in node.children[:2])
    if node.kind == "call" and node.text not in ("present", "top", "ever"):
        return from_panel(names, node.children[0])
    return False


def evaluate(env, durations, node, reaches=None, panels=frozenset()):
    """The value of an expression: a float, a stream, a panel or a universe."""
    reaches = reaches or {}
    if node.kind == "number":
        return float(node.text)
    if node.kind == "var":
        return env[node.text]
    if node.kind == "neg":
        value = evaluate(env, durations, node.children[0], reaches, panels)
        if is_stream(value) or isinstance(value, Panel):
            return each(value, lambda stream: [(t, -v) for t, v in stream])
        return -value
    if node.kind == "binop":
        left = evaluate(env, durations, node.children[0], reaches, panels)
        right = evaluate(env, durations, node.children[1], reaches, panels)
        return pair(left, right, lambda a, b: arithmetic(node.text, a, b))
    if node.kind == "call":
        name, args = node.text, node.children
        if name in ("shift", "lead"):
            value = evaluate(env, durations, args[0], reaches, panels)
            amount = duration_of(durations, args[1])
            move = amount if name == "shift" else -amount
            if isinstance(value, Universe):
                return Universe((k, [t + move for t in value[k]]) for k in sorted(value))
            return each(value, lambda stream: [(t + move, v) for t, v in stream])
        if name == "rolling":
            value = evaluate(env, durations, args[0], reaches, panels)
            least = int(args[4].text) if len(args) == 5 else None
            window, mode, how = duration_of(durations, args[1]), args[2].text, args[3].text
            return each(value, lambda stream: rolling(stream, window, mode, how, least))
        if name == "paired":
            a = evaluate(env, durations, args[0], reaches, panels)
            b = evaluate(env, durations, args[1], reaches, panels)
            least = int(args[5].text) if len(args) == 6 else None
            window, mode, how = duration_of(durations, args[2]), args[3].text, args[4].text
            return pair(a, b, lambda x, y: paired(x, y, window, mode, how, least))
        if name == "bar":
            value = evaluate(env, durations, args[0], reaches, panels)
            at_start = len(args) == 4 and args[3].text == "at_start"
            width, how = duration_of(durations, args[1]), args[2].text
            if isinstance(value, Panel):
                return bar_panel(value, width, how, at_start, reach(reaches, durations, args[0]))
            if from_panel(panels, args[0]) and value:
                # A stream made from a panel: its bars run as far as a panel's would.
                until = reach(reaches, durations, args[0])
                assert value[-1][0] <= until, "a row lies past what its stream can reach"
                return bar(value, width, how, at_start, until=until)
            return bar(value, width, how, at_start)
        if name == "asof":
            a = evaluate(env, durations, args[0], reaches, panels)
            b = evaluate(env, durations, args[1], reaches, panels)
            forward = len(args) == 3 and args[2].text == "forward"
            return pair(a, b, lambda x, y: asof(x, y, forward), reads=True)
        if name == "zscore":
            value = evaluate(env, durations, args[0], reaches, panels)
            return each(value, lambda stream: zscore(stream, args[1].text))
        if name == "minmax":
            value = evaluate(env, durations, args[0], reaches, panels)
            return each(value, lambda stream: minmax(stream, args[1].text))
        if name == "ewm":
            value = evaluate(env, durations, args[0], reaches, panels)
            halflife = duration_of(durations, args[1])
            return each(value, lambda stream: ewm(stream, halflife, args[2].text))
        if name == "fill":
            return pair(
                evaluate(env, durations, args[0], reaches, panels),
                evaluate(env, durations, args[1], reaches, panels),
                fill,
                reads=True,
            )
        if name == "present":
            return present(evaluate(env, durations, args[0], reaches, panels))
        if name == "ever":
            return ever(evaluate(env, durations, args[0], reaches, panels))
        if name == "top":
            return top(evaluate(env, durations, args[0], reaches, panels), int(args[1].text))
        if name == "across":
            panel = evaluate(env, durations, args[0], reaches, panels)
            universe = evaluate(env, durations, args[1], reaches, panels)
            return across(panel, universe, args[2].text)
        raise Unsupported(name)
    raise Unsupported(node.kind)


def duration_of(durations, node):
    if node.kind == "duration":
        return node.value
    return durations[node.text]


def run(decls, inputs):
    """Run a parsed, type-correct program. `inputs` maps each input name to
    a stream or a float. Returns {"features": {...}, "labels": {...}}."""
    env = dict(inputs)
    durations = {}
    # The end of the sample: the last row of any stream or panel input.
    stamps = []
    for value in inputs.values():
        if isinstance(value, Panel):
            stamps += [stream[-1][0] for stream in value.values() if stream]
        elif is_stream(value) and value:
            stamps.append(value[-1][0])
    end = max(stamps) if stamps else None
    reaches = {}
    panels = set()
    for name, value in inputs.items():
        if isinstance(value, Panel) or is_stream(value):
            reaches[name] = end
        if isinstance(value, Panel):
            panels.add(name)
    result = {"features": {}, "labels": {}}
    for decl in decls:
        word, name = decl["word"], decl["name"]
        if word == "input":
            continue
        body = decl["body"]
        if body.kind == "duration":
            durations[name] = body.value
            continue
        if body.kind == "var" and body.text in durations:
            durations[name] = durations[body.text]
            continue
        value = evaluate(env, durations, body, reaches, panels)
        env[name] = value
        reaches[name] = reach(reaches, durations, body)
        if from_panel(panels, body):
            panels.add(name)
        if isinstance(value, Universe):
            continue  # a universe is used by `across` and is never an output
        if word == "feature":
            result["features"][name] = value
        elif word == "label":
            result["labels"][name] = value
    return result


def parse(src):
    return parser_ref.Parser(src).program()
