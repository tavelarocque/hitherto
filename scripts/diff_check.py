#!/usr/bin/env python3
"""Differential test: the real type checker against the Python reference.

Runs `htoc --check` and hitherto/checker.py on the example programs and
on randomly generated programs, and fails on the first disagreement in
reported types, error message, error position or exit code.

The generator knows which names are in scope, what kind each one is and
which grid each stream is on, so most programs are well-formed. It then
makes deliberate mistakes at a low rate: an unknown name, a
redefinition, an argument of the wrong kind, two grids mixed in one
sum or one fill, a minimum count that is not a whole number, a lag an
annotation tries to lower, a feature that reads the future, and so on.

Usage, from the repo root after `dune build`:
    python3 scripts/diff_check.py            # 1000 random programs, seed 0
    python3 scripts/diff_check.py 5000 7     # 5000 random programs, seed 7
    python3 scripts/diff_check.py 1000 0 -v  # also list how often each error came up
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
from hitherto import checker as check_ref  # noqa: E402

NAMES = ["a", "b", "c", "d", "e", "f", "g", "h", "mid", "flow", "x", "y", "w", "k", "ret_1s"]
LAGS = ["0ms", "0ms", "0ms", "0ms", "0s", "0s", "-1ms", "-5ms", "-1s", "-1s", "-250ms", "-1min",
        "1ms", "5ms", "+2ms", "1s", "9223372036s", "-9223372036s"]
BARS = ["1s", "1s", "1s", "60s", "1min", "500ms", "5min"]
AMOUNTS = ["0s", "1ns", "1ms", "5ms", "250ms", "1s", "1s", "30s", "1min", "9223372036s"]
WINDOWS = ["1ns", "3ns", "2ms", "5ms", "1s", "10s", "30s", "60s", "1min", "5min", "9223372036s"]
WIDTHS = ["1s", "1s", "1s", "2s", "3s", "5s", "60s", "1min", "500ms", "5min"]
AGGREGATIONS = ["sum", "mean", "std", "min", "max", "first", "last", "count"]
PAIR_AGGS = ["cov", "corr", "beta"]
OPS = ["+", "-", "*", "/"]
ACROSS_MODES = ["rank", "demean", "zscore", "mean", "sum", "count"]
ONE_NUMBER_PER_BAR = ("mean", "sum", "count")

UNIT_NS = dict(check_ref.parser.UNITS)
ANY = object()  # "a stream on any grid will do"
UNSURE = "?"  # the generator has lost track of this stream's grid


def to_ns(text):
    number, unit = re.fullmatch(r"\+?(\d+)(ns|us|ms|s|min)", text).groups()
    return int(number) * UNIT_NS[unit]


def grid_words(grid):
    return "event" if grid is None else "bar " + check_ref.parser.duration_text(grid)


class Scope:
    """What the generator believes is defined. It can be wrong after a
    deliberate mistake, which is fine: both checkers see the same text."""

    def __init__(self, rng, panels=True):
        self.rng = rng
        # With `panels` off the generator writes streams only, and draws the
        # same random numbers it drew before panels existed.
        self.panels = panels
        # A panel is kept under "stream" here: every rule treats the two alike,
        # so an expression built for streams is as valid with a panel in it.
        self.kinds = {}  # name -> "stream" | "num" | "known_duration" | "unknown_duration" | "universe"
        self.panel_names = set()  # the names under "stream" believed to be panels
        self.late_universes = set()  # input universes declared with a lag above zero
        self.declared = {}  # input stream name -> (grid text, lag text)
        self.grids = {}  # stream name -> None for event, bar width in ns, or UNSURE
        self.durations = {}  # known duration name -> ns

    def fresh(self):
        free = [n for n in NAMES if n not in self.kinds]
        if not free or self.rng.random() < 0.02:
            return self.rng.choice(NAMES)  # sometimes a redefinition
        return self.rng.choice(free)

    def pick(self, kind):
        names = [n for n, k in self.kinds.items() if k == kind]
        return self.rng.choice(names) if names else None

    def pick_stream(self, grid=ANY):
        names = [
            n
            for n, k in self.kinds.items()
            if k == "stream" and (grid is ANY or self.grids.get(n, UNSURE) == grid)
        ]
        return self.rng.choice(names) if names else None

    def add_input(self, name):
        grid, lag = stream_parts(self.rng)
        self.kinds[name] = "stream"
        self.declared[name] = (grid, lag)
        self.grids[name] = None if grid == "event" else to_ns(grid[4:])
        self.panel_names.discard(name)
        if self.panels and self.rng.random() < 0.30:
            self.panel_names.add(name)
        return "input %s : %s[%s, lag %s]" % (name, self.word(name), grid, lag)

    def word(self, name):
        return "Panel" if name in self.panel_names else "Stream"

    def reads_a_panel(self, text):
        """Whether the generator believes this expression is a panel. An
        `across` that gives one number per bar is a stream whatever it
        reads, so those calls are taken out before looking."""
        text = without_collapsing_across(text)
        return any(re.search(r"\b%s\b" % re.escape(n), text) for n in self.panel_names)

    def pick_panel(self, grid=ANY):
        names = sorted(
            n for n in self.panel_names
            if self.kinds.get(n) == "stream" and (grid is ANY or self.grids.get(n, UNSURE) == grid)
        )
        return self.rng.choice(names) if names else None

    def bar_panel(self, grid=ANY):
        """A panel expression on a bar grid: a bar panel in scope, or an
        event one put into bars. None if there is no panel at all."""
        if grid is ANY:
            bars = sorted(
                n for n in self.panel_names
                if self.kinds.get(n) == "stream" and isinstance(self.grids.get(n), int)
            )
            if bars:
                name = self.rng.choice(bars)
                return name, self.grids[name]
            grid = to_ns(self.rng.choice(BARS))
        name = self.pick_panel(grid)
        if name:
            return name, grid
        name = self.pick_panel(None)
        if name and isinstance(grid, int):
            return "bar(%s, %s, last)" % (name, check_ref.parser.duration_text(grid)), grid
        return None

    def add_universe(self, name):
        """An input universe: nearly always on a bar grid, as it has to be."""
        grid = "event" if self.rng.random() < 0.06 else "bar " + self.rng.choice(BARS)
        lag = self.rng.choice(LAGS)
        self.kinds[name] = "universe"
        self.grids[name] = None if grid == "event" else to_ns(grid[4:])
        self.late_universes.discard(name)
        if not lag.startswith("-") and to_ns(lag) > 0:
            self.late_universes.add(name)
        return "input %s : Universe[%s, lag %s]" % (name, grid, lag)


def without_collapsing_across(text):
    """The text with every `across(..., mean | sum | count)` replaced by a
    number, innermost calls included."""
    while True:
        changed = False
        start = text.find("across(")
        while start >= 0:
            depth, i = 0, start + len("across")
            while i < len(text):
                if text[i] == "(":
                    depth += 1
                elif text[i] == ")":
                    depth -= 1
                    if depth == 0:
                        break
                i += 1
            if i >= len(text):
                break  # unbalanced: leave it
            last_word = text[start:i].rsplit(",", 1)[-1].strip()
            if last_word in ONE_NUMBER_PER_BAR:
                text = text[:start] + "0" + text[i + 1:]
                changed = True
                break
            start = text.find("across(", start + 1)
        if not changed:
            return text


def stream_parts(rng):
    grid = "event" if rng.random() < 0.5 else "bar " + rng.choice(BARS)
    return grid, rng.choice(LAGS)


def stream_type(rng):
    return "Stream[%s, lag %s]" % stream_parts(rng)


def duration_expr(rng, scope, literals):
    """A duration argument: usually a literal, sometimes a let-bound name,
    rarely a deliberate mistake. Returns (text, ns or None)."""
    roll = rng.random()
    known = scope.pick("known_duration")
    if roll < 0.80 or (roll < 0.96 and not known):
        text = rng.choice(literals)
        return text, to_ns(text)
    if roll < 0.96:
        return known, scope.durations.get(known)
    # A duration only known at run time, zero, a number, a stream or a stranger.
    unknown = scope.pick("unknown_duration")
    if unknown and rng.random() < 0.4:
        return unknown, None
    if rng.random() < 0.4:
        return "0s", 0
    for kind in rng.sample(["num", "stream"], 2):
        name = scope.pick(kind)
        if name and rng.random() < 0.5:
            return name, None
    return rng.choice(["1", "nobody", "-5s", "1s + 1s"]), None


def bar_multiple(rng, grid, counts):
    """On a bar grid, usually a whole number of bars. None means: no preference."""
    if isinstance(grid, int) and grid > 0 and rng.random() < 0.88:
        return check_ref.parser.duration_text(grid * rng.choice(counts))
    return None


def num_expr(rng, scope):
    roll = rng.random()
    name = scope.pick("num")
    if roll < 0.3 and name:
        return name
    if roll < 0.85:
        return rng.choice(["1", "2", "0.5", "100", "0.001"])
    if roll < 0.93:
        return "(%s %s %s)" % (num_expr(rng, scope), rng.choice(OPS), num_expr(rng, scope))
    return "-%s" % rng.choice(["1", name or "2"])


def word(rng, good, bad):
    """A mode word: nearly always a valid one."""
    if rng.random() < 0.97:
        return rng.choice(good)
    return rng.choice(bad)


def across_expr(rng, scope, grid=ANY):
    """An `across` of a panel and a universe, usually a valid one. Returns
    (text, grid), or None when there is no panel or no universe to use."""
    wanted = grid if isinstance(grid, int) else ANY
    universes = sorted(
        n for n, k in scope.kinds.items()
        if k == "universe" and isinstance(scope.grids.get(n), int)
        and (wanted is ANY or scope.grids[n] == wanted)
    )
    u_grid = scope.grids[rng.choice(universes)] if universes else wanted
    made = scope.bar_panel(u_grid)
    if made is None:
        return None
    panel, p_grid = made
    style = rng.random()
    event_panel = scope.pick_panel(None)
    if event_panel and style < 0.05:
        # Built from a panel that is not in bars, which no universe can be.
        universe = "%s(%s%s)" % rng.choice(
            [("ever", event_panel, ""), ("ever", event_panel, ""), ("present", event_panel, ""),
             ("top", event_panel, ", 5")]
        )
    elif universes and style < 0.55:
        universe = rng.choice([n for n in universes if scope.grids[n] == p_grid] or universes)
    elif style < 0.75:
        universe = "present(%s)" % panel
    elif style < 0.88:
        universe = "top(%s, %s)" % (panel, rng.choice(["1", "3", "10", "100", "010"]))
    else:
        universe = "ever(%s)" % panel
    how = word(rng, ACROSS_MODES, ["median", "std", "trailing", "1", "rank()"])
    slip = rng.random()
    stream = scope.pick_stream() or "x"
    if slip < 0.02:
        return "across(%s, %s)" % (panel, universe), UNSURE
    if slip < 0.04:
        return "across(%s, %s, %s)" % (universe, panel, how), UNSURE
    if slip < 0.06:
        return "across(%s, %s, %s)" % (stream, universe, how), UNSURE
    if slip < 0.11:
        return "across(%s, %s, %s)" % (panel, rng.choice([panel, panel, panel, stream, "1", "5s"]), how), UNSURE
    if slip < 0.12:
        return "across(%s, %s, %s, %s)" % (panel, universe, how, how), UNSURE
    if slip < 0.16:
        # A universe that is often on some other grid, sometimes with a bad
        # mode as well: the grids are reported first.
        other = scope.pick("universe") or universe
        mode = how if rng.random() < 0.5 else rng.choice(["median", "std", "1"])
        return "across(%s, %s, %s)" % (panel, other, mode), UNSURE
    if slip < 0.22:
        # Two things wrong at once: the first argument is reported.
        return rng.choice([
            "across(nobody, nowhere, %s)" % how,
            "across(mystery(%s), nowhere, %s)" % (panel, how),
            "across(%s + 5s, 1s * %s, %s)" % (panel, panel, how),
            "across(%s, %s, median)" % (stream, panel),
            "across(1, 2, 3)",
        ]), UNSURE
    if isinstance(p_grid, int) and slip < 0.45:
        # A panel that is itself late, so the lag and the causes of both
        # sides are in play.
        width = check_ref.parser.duration_text(p_grid)
        twice = check_ref.parser.duration_text(2 * p_grid)
        panel = rng.choice([
            "lead(%s, %s)" % (panel, width),
            "lead(%s, %s)" % (panel, twice),
            "rolling(%s, %s, centred, mean)" % (panel, twice),
            "shift(%s, %s)" % (panel, width),
        ])
    return "across(%s, %s, %s)" % (panel, universe, how), p_grid


def stream_expr(rng, scope, depth, grid=ANY):
    """A stream-valued expression. Returns (text, the grid the generator
    believes it has). With `grid` given, it tries for that grid."""
    if scope.panels and depth > 0 and scope.panel_names and rng.random() < 0.10:
        made = across_expr(rng, scope, grid)
        if made:
            return made
    name = scope.pick_stream(grid) or scope.pick_stream()
    roll = rng.random()
    if (depth <= 0 or roll < 0.22) and name:
        return name, scope.grids.get(name, UNSURE)
    if depth < -2:
        return "nobody", UNSURE  # no stream is in scope, so stop instead of nesting forever

    if roll < 0.38:  # shift and lead
        inner, g = stream_expr(rng, scope, depth - 1, grid)
        fname = "shift" if rng.random() < 0.75 else "lead"
        if rng.random() < 0.02:
            return "%s(%s)" % (fname, inner), g  # wrong number of arguments
        amount = bar_multiple(rng, g, [0, 1, 1, 2, 5, 60]) or duration_expr(rng, scope, AMOUNTS)[0]
        return "%s(%s, %s)" % (fname, inner, amount), g

    if roll < 0.51:  # rolling
        inner, g = stream_expr(rng, scope, depth - 1, grid)
        window = bar_multiple(rng, g, [1, 2, 3, 4, 10, 60]) or duration_expr(rng, scope, WINDOWS)[0]
        mode = word(rng, ["trailing", "trailing", "centred"], ["centered", "mean", "5s", "nobody"])
        how = word(rng, AGGREGATIONS, ["median", "trailing", "1", name or "x", "sum()"])
        if rng.random() < 0.02:
            return "rolling(%s, %s, %s)" % (inner, window, mode), g
        least_roll = rng.random()
        if least_roll < 0.70:
            least = ""
        elif least_roll < 0.90:  # a minimum count, nearly always a good one
            least = ", " + rng.choice(["1", "1", "2", "2", "3", "5", "10", "010", "999999999"])
        else:
            least = ", " + rng.choice(
                ["0", "00", "1.5", "2.0", "-1", "1000000000", "1000000000", "01000000000", "5s",
                 "trailing", "1 + 1", name or "x", scope.pick("num") or "nobody", "2, 2"]
            )
        return "rolling(%s, %s, %s, %s%s)" % (inner, window, mode, how, least), g

    if roll < 0.63:  # bar
        inner, g = stream_expr(rng, scope, depth - 1)
        if isinstance(g, int) and g > 0 and rng.random() < 0.85:
            # Regrouping bars: usually a whole number of the old ones.
            width_ns = g * rng.choice([1, 1, 2, 5, 60])
            width = check_ref.parser.duration_text(width_ns)
        else:
            width, width_ns = duration_expr(rng, scope, WIDTHS)
        how = word(rng, AGGREGATIONS, ["median", "at_start", "2", name or "x"])
        stamp_roll = rng.random()
        if stamp_roll < 0.62:
            stamp = ""
        elif stamp_roll < 0.72:
            stamp = ", at_end"
        elif stamp_roll < 0.96:
            stamp = ", at_start"
        elif stamp_roll < 0.98:
            stamp = ", " + rng.choice(["at_begin", "last", "1", "at_start, at_start"])
        else:
            return "bar(%s, %s)" % (inner, width), UNSURE
        return "bar(%s, %s, %s%s)" % (inner, width, how, stamp), (
            width_ns if width_ns is not None else UNSURE
        )

    if roll < 0.71:  # asof
        left, g = stream_expr(rng, scope, depth - 1, grid)
        right, _ = stream_expr(rng, scope, depth - 1)
        direction_roll = rng.random()
        if direction_roll < 0.60:
            direction = ""
        elif direction_roll < 0.72:
            direction = ", backward"
        elif direction_roll < 0.94:
            direction = ", forward"
        elif direction_roll < 0.98:
            direction = ", " + rng.choice(["forwards", "sum", "1", "forward, forward"])
        else:
            return "asof(%s)" % left, g
        return "asof(%s, %s%s)" % (left, right, direction), g

    if roll < 0.865:  # arithmetic
        left, g = stream_expr(rng, scope, depth - 1, grid)
        op = rng.choice(OPS)
        style = rng.random()
        if style < 0.45:
            same = g if g != UNSURE and rng.random() < 0.92 else ANY
            right, _ = stream_expr(rng, scope, depth - 1, same)
            text = "%s %s %s" % (left, op, right)
        elif style < 0.80:
            text = "%s %s %s" % (left, op, num_expr(rng, scope))
        else:
            text = "%s %s %s" % (num_expr(rng, scope), op, left)
        if rng.random() < 0.5:
            text = "(%s)" % text
        return text, g

    if roll < 0.89:
        inner, g = stream_expr(rng, scope, depth - 1, grid)
        return "-%s" % inner, g
    if roll < 0.91:
        inner, g = stream_expr(rng, scope, depth - 1, grid)
        mode = word(rng, ["expanding", "expanding", "full_sample"], ["rolling", "full", "1"])
        # zscore or minmax, which are typed alike. The choice is read
        # off the argument and not drawn, so that adding minmax left
        # every other draw of this generator where it was.
        scale = "minmax" if len(inner) % 2 else "zscore"
        if rng.random() < 0.03:
            return "%s(%s)" % (scale, inner), g
        return "%s(%s, %s)" % (scale, inner, mode), g
    if roll < 0.935:  # fill
        inner, g = stream_expr(rng, scope, depth - 1, grid)
        slip = rng.random()
        if slip < 0.03:
            return "fill(%s)" % inner, g
        if slip < 0.12:
            return "fill(%s, %s)" % (inner, rng.choice(["5s", "5s", "1min", name or "x", "expanding", "0, 0"])), g
        if slip < 0.50:
            # From a second stream: usually on the same grid, as the rule needs.
            same = g if g != UNSURE and rng.random() < 0.90 else ANY
            other, _ = stream_expr(rng, scope, depth - 1, same)
            return "fill(%s, %s)" % (inner, other), g
        return "fill(%s, %s)" % (inner, num_expr(rng, scope)), g
    if roll < 0.95:  # paired
        left, g = stream_expr(rng, scope, depth - 1, grid)
        same = g if g != UNSURE and rng.random() < 0.90 else ANY
        right, _ = stream_expr(rng, scope, depth - 1, same)
        window = bar_multiple(rng, g, [1, 2, 3, 4, 10, 60]) or duration_expr(rng, scope, WINDOWS)[0]
        mode = word(rng, ["trailing", "trailing", "centred"], ["centered", "beta", "5s", "nobody"])
        how = word(rng, PAIR_AGGS, ["sum", "std", "correlation", "1", name or "x"])
        slip = rng.random()
        if slip < 0.03:
            return "paired(%s, %s, %s, %s)" % (left, right, window, mode), g
        if slip < 0.06:
            return "paired(%s, %s, %s)" % (left, window, how), g
        if slip < 0.20:
            least = ", " + rng.choice(["2", "3", "10", "999999999", "0", "1.5", "5s", "trailing", "2, 2"])
        else:
            least = ""
        return "paired(%s, %s, %s, %s, %s%s)" % (left, right, window, mode, how, least), g
    if roll < 0.955:
        inner, g = stream_expr(rng, scope, depth - 1, grid)
        return "(%s)" % inner, g

    # Deliberate mistakes.
    other = name or "x"
    mistake = rng.choice([
        "zscore(1, expanding)",
        "fill(1, 0)",
        "fill(5s, %s)" % other,
        "zscore(%s, expanding, 1)" % other,
        "asof(1, %s)" % other,
        "asof(%s, 5s)" % other,
        "mystery(%s)" % other,
        "%s + 5s" % other,
        "1s * %s" % other,
        "-5s",
        "nobody",
        "trailing",
        "1",
        "5s",
        scope.pick("num") or "2",
        "lead(%s, 1s, 2s)" % other,
        "rolling()",
        "bar(%s, 1s, sum, at_start, 1)" % other,
        "shift(1, 1s)",
        "lead(5s, 1s)",
        "rolling(1, 1s, trailing, sum)",
        "rolling(%s, 1s, trailing, sum, 0)" % other,
        "rolling(%s, 1s, trailing, sum, 2, 2)" % other,
        "paired(%s, 1, 1s, trailing, cov)" % other,
        "paired(%s, %s, 5s, trailing, mean)" % (other, other),
        "paired(%s, %s, 0s, centred, corr)" % (other, other),
        "paired(%s, %s, %s, trailing, beta)" % (other, other, other),
        "paired(%s, %s, 5s, trailing, cov, 0)" % (other, other),
        "paired(%s, %s, 5s, centred, corr, 1.5)" % (other, other),
        "fill(%s, %s, %s)" % (other, other, other),
        "bar(1s, 1s, sum)",
    ])
    # The mistakes with zscore are made with minmax half the time, chosen
    # without a draw, as above.
    if len(other) % 2 == 0:
        mistake = mistake.replace("zscore", "minmax")
    return mistake, UNSURE


def universe_decl(rng, scope, name):
    """A declaration about a universe: a new one, or one moved or annotated."""
    known = scope.pick("universe")
    roll = rng.random()
    made = scope.bar_panel() if scope.panel_names and rng.random() < 0.45 else None
    if made:
        # A universe read off a panel. The panel is usually on a bar grid.
        panel, grid = made
        if rng.random() < 0.20:
            # Not a panel on a bar grid: an event panel, or a single stream.
            panel, grid = scope.pick_panel(None) or scope.pick_stream() or "x", UNSURE
        scope.kinds[name] = "universe"
        scope.grids[name] = grid
        scope.late_universes.discard(name)
        kind = rng.random()
        if grid is UNSURE and kind < 0.5:
            kind = 0.9  # `ever` of a panel that is not in bars, often
        if kind < 0.40:
            body = "present(%s)" % panel
        elif kind < 0.75:
            count = rng.choice(["1", "5", "10", "100", "100", "010", "999999999"])
            if rng.random() < 0.30:
                count = rng.choice(["0", "00", "1.5", "-1", "1000000000", "5s", scope.pick("num") or "nobody", "2, 2"])
            body = "top(%s, %s)" % (panel, count)
        else:
            body = "ever(%s)" % panel
        if rng.random() < 0.10:
            body = rng.choice(["present()", "present(%s, %s)" % (panel, panel), "top(%s)" % panel,
                               "ever(%s, 1)" % panel, "present(1)", "ever(5s)", "top(1, 1)",
                               "top(1, 0)", "top(%s, 0)" % (scope.pick_stream() or "x"), "ever()",
                               "top(nobody, 1.5)", "top(%s, 1, 1)" % panel])
        return "let %s = %s" % (name, body)
    if not known or roll < 0.40:
        return scope.add_universe(name)
    grid = scope.grids.get(known, UNSURE)
    scope.kinds[name] = "universe"
    scope.grids[name] = grid
    if roll < 0.80:
        amount = bar_multiple(rng, grid, [1, 1, 2, 3, 60]) or rng.choice(AMOUNTS)
        return "let %s = %s(%s, %s)" % (name, rng.choice(["shift", "lead"]), known, amount)
    width = grid_words(grid) if grid not in (UNSURE, None) else "bar 1s"
    lag = rng.choice(["9223372036s", "9223372036s", "0ms", "-1s"])
    kind = rng.choice(["Universe", "Universe", "Universe", "Panel", "Stream"])
    return "let %s : %s[%s, lag %s] = %s" % (name, kind, width, lag, known)


def universe_mistake(rng, scope, body):
    """A universe put where a series belongs."""
    u = scope.pick("universe")
    return rng.choice([
        u, u, "%s + %s" % (u, body), "%s * %s" % (body, u), "-%s" % u, "-%s" % u, "%s + 5s" % u,
        "5s * %s" % u, "1 - %s" % u, "fill(%s, %s)" % (body, u),
        "rolling(%s, 1s, trailing, sum)" % u, "bar(%s, 1s, count)" % u, "asof(%s, %s)" % (body, u),
        "asof(%s, %s)" % (u, body), "zscore(%s, expanding)" % u, "fill(%s, 0)" % u,
        "fill(%s, %s)" % (body, u), "shift(%s, %s)" % (body, u), "lead(%s, 1s)" % u,
    ])


def late_feature(rng, scope, name):
    """A feature that is one step away from an input declared late, or None.

    Such a feature is refused, and the message must still name the input
    as the cause after the step. Each step here is one that leaves the
    lag alone, so a function that dropped the causes would show.
    """
    late = [
        n for n, (grid, lag) in sorted(scope.declared.items())
        if scope.kinds.get(n) == "stream" and not lag.startswith("-") and to_ns(lag) > 0
    ]
    if not late:
        return None
    x = rng.choice(late)
    grid = scope.grids.get(x, UNSURE)
    window = bar_multiple(rng, grid, [1, 2, 60]) or "1s"
    body = rng.choice([
        "fill(%s, 0)" % x, "fill(%s, 0)" % x, "fill(%s, 1.5)" % x, "fill(%s, %s)" % (x, x), "-%s" % x,
        "%s * 2" % x, "2 * %s" % x, "%s + %s" % (x, x), "zscore(%s, expanding)" % x,
        "asof(%s, %s)" % (x, x), "shift(%s, 0s)" % x,
        "rolling(%s, %s, trailing, mean)" % (x, window), "rolling(%s, %s, trailing, sum, 2)" % (x, window),
    ])
    scope.kinds[name] = "stream"
    scope.grids[name] = grid
    scope.panel_names.discard(name)
    if scope.reads_a_panel(body):
        scope.panel_names.add(name)
    return "feature %s = %s" % (name, body)


def late_across_feature(rng, scope, name):
    """A feature that compares stocks over a universe known too late, or None.

    It is refused, and the message has to name what made the universe
    late: an input declared late, a `lead`, a centred window, or `ever`.
    """
    made = scope.bar_panel()
    if made is None:
        return None
    panel, grid = made
    width = check_ref.parser.duration_text(grid)
    twice = check_ref.parser.duration_text(2 * grid)
    how = rng.choice(ACROSS_MODES)
    late = sorted(n for n in scope.late_universes if scope.grids.get(n) == grid)
    bodies = [
        "across(%s, ever(%s), %s)" % (panel, panel, how),
        "across(%s, ever(%s), %s)" % (panel, panel, how),
        "%s - across(%s, ever(%s), mean)" % (panel, panel, panel),
        "across(%s, present(lead(%s, %s)), %s)" % (panel, panel, width, how),
        "across(%s, top(lead(%s, %s), 3), %s)" % (panel, panel, width, how),
        "across(%s, lead(present(%s), %s), %s)" % (panel, panel, width, how),
        "across(%s, shift(ever(%s), 60min), %s)" % (panel, panel, how),
        # The panel is the late side, or both are late by the same amount.
        "across(lead(%s, %s), present(%s), %s)" % (panel, width, panel, how),
        "across(lead(%s, %s), lead(present(%s), %s), %s)" % (panel, twice, panel, width, how),
        "across(lead(%s, %s), lead(top(%s, 5), %s), %s)" % (panel, width, panel, width, how),
        "across(rolling(%s, %s, centred, sum), present(%s), %s)" % (panel, twice, panel, how),
    ]
    if late:
        bodies += ["across(%s, %s, %s)" % (panel, rng.choice(late), how)] * 3
    body = rng.choice(bodies)
    scope.kinds[name] = "stream"
    scope.grids[name] = grid
    scope.panel_names.discard(name)
    if scope.reads_a_panel(body):
        scope.panel_names.add(name)
    return "feature %s = %s" % (name, body)


def random_decl(rng, scope):
    roll = rng.random()
    name = scope.fresh()
    if scope.panels and rng.random() < 0.07:
        return universe_decl(rng, scope, name)
    if scope.panels and rng.random() < 0.03:
        late = late_feature(rng, scope, name)
        if late:
            return late
    if scope.panels and scope.panel_names and rng.random() < 0.06:
        late = late_across_feature(rng, scope, name)
        if late:
            return late
    if roll < 0.22:
        kind_roll = rng.random()
        if kind_roll < 0.75:
            return scope.add_input(name)
        if kind_roll < 0.88:
            scope.kinds[name] = "num"
            return "input %s : Num" % name
        if kind_roll < 0.99:
            scope.kinds[name] = "unknown_duration"
            return "input %s : Duration" % name
        scope.kinds[name] = "stream"
        scope.grids[name] = UNSURE
        return "input %s : Stream[bar 0s, lag 0ms]" % name  # a grid with no width
    if roll < 0.30:
        if rng.random() < 0.7:
            text = rng.choice(AMOUNTS + WINDOWS + WIDTHS)
            scope.kinds[name] = "known_duration"
            scope.durations[name] = to_ns(text)
            annotation = " : Duration" if rng.random() < 0.3 else ""
            return "let %s%s = %s" % (name, annotation, text)
        scope.kinds[name] = "num"
        annotation = rng.choice(["", "", "", " : Num", " : Duration"])
        return "let %s%s = %s" % (name, annotation, num_expr(rng, scope))
    if roll < 0.38 and scope.declared:
        # An annotated let of an input. The annotation usually agrees: the same
        # grid, and the same lag or a later one. Sometimes it is arbitrary.
        source = rng.choice(sorted(scope.declared))
        grid, lag = scope.declared[source]
        scope.kinds[name] = "stream"
        scope.grids[name] = scope.grids.get(source, UNSURE)
        kind = scope.word(source)
        if kind == "Panel":
            scope.panel_names.add(name)
        else:
            scope.panel_names.discard(name)
        if scope.panels and rng.random() < 0.06:
            kind = rng.choice(["Stream", "Panel", "Universe"])  # often the wrong kind
        style = rng.random()
        if style < 0.45:
            annotation = "%s[%s, lag %s]" % (kind, grid, lag)
        elif style < 0.80:
            annotation = "%s[%s, lag 9223372036s]" % (kind, grid)
        elif style < 0.97:
            annotation = kind + stream_type(rng)[len("Stream"):]
            scope.grids[name] = UNSURE
        else:
            annotation = "Num"
        return "let %s : %s = %s" % (name, annotation, source)

    body, grid = stream_expr(rng, scope, rng.randint(0, 3))
    if scope.panels and scope.pick("universe") and rng.random() < 0.15:
        body, grid = universe_mistake(rng, scope, body), UNSURE
    scope.kinds[name] = "stream"
    scope.grids[name] = grid
    kind = "Stream"
    scope.panel_names.discard(name)
    if scope.reads_a_panel(body):
        kind = "Panel"
        scope.panel_names.add(name)
    if roll < 0.46 and grid != UNSURE:
        # An annotated let of a computed series, on the grid the generator
        # expects and with the latest lag there is, so it usually passes.
        return "let %s : %s[%s, lag 9223372036s] = %s" % (name, kind, grid_words(grid), body)
    if roll < 0.72:
        return "let %s = %s" % (name, body)
    if rng.random() < 0.5:
        # Features are often shifted well back, so that many are accepted.
        if rng.random() < 0.45:
            body = "shift(%s, %s)" % (body, rng.choice(["5min", "5min", "60min", "9223372036s"]))
        return "feature %s = %s" % (name, body)
    return "label %s = %s" % (name, body)


def random_program(rng, panels=True):
    scope = Scope(rng, panels)
    lines = []
    for _ in range(rng.choice([0, 1, 1, 2, 2, 2, 3, 3])):  # usually start with streams in scope
        lines.append(scope.add_input(scope.fresh()))
    for _ in range(rng.randint(0, 9)):
        indent = rng.choice(["", "", "", "  ", "\t"])
        lines.append(indent + random_decl(rng, scope))
        if rng.random() < 0.15:
            lines.append(rng.choice(["", "# a note"]))
    if rng.random() < 0.02:
        lines.append(rng.choice(["let = 1", "input z : Stream[event, lag 1.5s]", "@"]))
    if panels and rng.random() < 0.01:
        lines.append(rng.choice(["input z : Panel[bar 0s, lag 0ms]", "input z : Universe[bar 0s, lag 0ms]"]))
    return "\n".join(lines) + rng.choice(["", "\n"])


def error_kind(stderr_text):
    """The message with every name and number blanked, to count errors by kind."""
    message = stderr_text.split("error: ", 1)[1].split("\n")[0].strip()
    message = re.sub(r"`[^`]*`", "`_`", message)  # names
    message = re.sub(r"[+-]?\d+(ns|us|ms|s|min)?", "N", message)
    return message[:60]


def run_htoc(path):
    p = subprocess.run([HTOC, "--check", path], capture_output=True)
    return p.stdout.decode("latin-1"), p.stderr.decode("latin-1"), p.returncode


def compare(path, label):
    got = run_htoc(path)
    want = check_ref.run(path)
    if got != want:
        with open(path, "rb") as f:
            print("DISAGREEMENT on %s" % label)
            print("source:\n%s" % f.read().decode("latin-1"))
        for name, g, w in zip(("stdout", "stderr", "exit code"), got, want):
            if g != w:
                print("--- %s from htoc:\n%s" % (name, g))
                print("--- %s from the reference:\n%s" % (name, w))
        return False
    return True


def main():
    numbers = [a for a in sys.argv[1:] if a != "-v"]
    count = int(numbers[0]) if len(numbers) > 0 else 1000
    seed = int(numbers[1]) if len(numbers) > 1 else 0
    if not os.path.exists(HTOC):
        print("htoc is not built. Run `dune build` first.")
        return 2

    examples = sorted(glob.glob(os.path.join(ROOT, "examples", "*.hto")))
    for path in examples:
        if not compare(path, os.path.relpath(path, ROOT)):
            return 1

    # Each leak program must be rejected with exactly the text in its .expected file.
    for expected_path in sorted(glob.glob(os.path.join(ROOT, "examples", "*.expected"))):
        with open(expected_path, "rb") as f:
            want = f.read().decode("latin-1")
        name = os.path.basename(expected_path)[: -len(".expected")] + ".hto"
        p = subprocess.run(
            [HTOC, "--check", name], cwd=os.path.join(ROOT, "examples"), capture_output=True
        )
        got = p.stderr.decode("latin-1")
        if got != want or p.returncode != 1:
            print("examples/%s is not rejected the way its .expected file says" % name)
            print("--- from htoc (exit code %d):\n%s" % (p.returncode, got))
            print("--- expected:\n%s" % want)
            return 1

    rng = random.Random(seed)
    outcomes = {}
    explained = 0  # errors that came with at least one cause line
    with tempfile.TemporaryDirectory() as tmp:
        path = os.path.join(tmp, "random.hto")
        for i in range(count):
            with open(path, "wb") as f:
                f.write(random_program(rng).encode("latin-1"))
            _, err, code = check_ref.run(path)
            key = "accepted" if code == 0 else error_kind(err)
            outcomes[key] = outcomes.get(key, 0) + 1
            if "\n  cause : " in err:
                explained += 1
            if not compare(path, "random program %d (seed %d)" % (i, seed)):
                return 1

    accepted = outcomes.pop("accepted", 0)
    print(
        "checker agrees with the reference on %d example files and %d random programs, "
        "seed %d: %d accepted, %d rejected across %d kinds of error, %d with causes listed"
        % (len(examples), count, seed, accepted, count - accepted, len(outcomes), explained)
    )
    if "-v" in sys.argv:
        for key, n in sorted(outcomes.items(), key=lambda kv: -kv[1]):
            print("  %5d  %s" % (n, key.strip()))
    return 0


if __name__ == "__main__":
    sys.exit(main())
