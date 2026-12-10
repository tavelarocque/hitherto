"""The code generator of the Python compiler.

lib/emit.ml turns a checked program into Python with pandas. This file
does the same from the parser and type checker in this package, so that
a program can be compiled with no OCaml at all. Its output has to be the
output of `htoc`, character for character, and scripts/diff_gen.py holds
it to that on the example files and on thousands of random programs.

It is a second writing of the same design and not an independent one:
the rules for what Python to write were read off lib/emit.ml. So
agreement between the two shows that neither has slipped, and says
nothing about whether the design is right. That is what
scripts/diff_emit.py is for, which runs the generated code against an
interpreter that shares nothing with either generator.

Like lib/emit.ml, this must only be given a program the checker
accepted. It does not check kinds, arities or mode words again.
"""

import os

from . import checker, lexer, parser
from .version import VERSION


class Unchecked(Exception):
    """Reaching this means the program was not type checked first."""

    def __init__(self, what):
        super().__init__("emit: %s, which the checker rejects" % what)


# --- names ---
#
# A name in the source becomes the same name in Python, unless Python or
# the generated code already uses that word. Then it gets a trailing
# underscore. A name that already ends in an underscore gets one more, so
# two different source names can never become the same Python name.

PYTHON_WORDS = (
    "False", "None", "True", "and", "as", "assert", "async", "await", "break", "class",
    "continue", "def", "del", "elif", "else", "except", "finally", "for", "from", "global",
    "if", "import", "in", "is", "lambda", "nonlocal", "not", "or", "pass", "raise", "return",
    "try", "while", "with", "yield", "match", "case", "type",
)  # fmt: skip
GENERATED_WORDS = ("pd", "hto_rt", "run")

# The names the generated code binds for itself. `py_name` never gives a
# name that ends in exactly one underscore unless the name without it is
# in one of the two lists above, and `end`, `s`, `a` and `b` are in
# neither. So no name from the source can become one of these.
END = "end_"
ONE = "s_"
LEFT = "a_"
RIGHT = "b_"


def py_name(name):
    if name in PYTHON_WORDS or name in GENERATED_WORDS or name.endswith("_"):
        return name + "_"
    return name


# --- literals ---


def number(text):
    """A whole number keeps its digits but loses leading zeros, which
    Python does not allow. A number with a decimal point is valid Python
    as it is."""
    if "." in text:
        return text
    return text[: len(text) - 1].lstrip("0") + text[-1]


def timedelta(ns):
    return 'pd.Timedelta("%s")' % parser.duration_text(ns)


# Durations are 64-bit whole numbers in the OCaml compiler, where adding
# two of them wraps round at the ends. To write the same text this file
# has to wrap the same way.
def wrapped(n):
    return (n + 2**63) % 2**64 - 2**63


def duration_value(known, node):
    """A duration argument is a literal or a name bound to one."""
    if node.kind == "duration":
        return node.value
    if node.kind == "var":
        if node.text in known:
            return known[node.text]
        raise Unchecked("an unknown duration")
    raise Unchecked("a duration that is not a literal or a name")


def word(node):
    if node.kind == "var":
        return node.text
    raise Unchecked("a mode that is not a word")


# --- kinds ---
#
# What an expression is, as far as the generator needs to know: a number,
# one stream, a stream for each symbol, or a universe.

NUM, STREAM, PANEL, UNIVERSE, BITEMPORAL = "num", "stream", "panel", "universe", "bitemporal"
COLLAPSING = ("mean", "sum", "count")


def wider(a, b):
    """Two series together: a panel if either is one."""
    if PANEL in (a, b):
        return PANEL
    if STREAM in (a, b):
        return STREAM
    if UNIVERSE in (a, b):
        raise Unchecked("a universe used as a series")
    return NUM


class Env:
    def __init__(self):
        self.known = {}  # names bound to a duration fixed in the program
        self.kinds = {}  # every other name
        self.bounds = {}  # how far each stream and panel can reach
        self.from_panel = {}  # whether a name's rows come, in part, from a panel
        self.uses_end = False  # whether the end of the sample has been used


def kind_of(env, node):
    if node.kind == "number":
        return NUM
    if node.kind == "duration":
        raise Unchecked("a duration used as a value")
    if node.kind == "var":
        if node.text in env.kinds:
            return env.kinds[node.text]
        raise Unchecked("an unknown name")
    if node.kind == "neg":
        return kind_of(env, node.children[0])
    if node.kind == "binop":
        return wider(kind_of(env, node.children[0]), kind_of(env, node.children[1]))
    f, args = node.text, node.children
    if f in ("shift", "lead", "rolling", "bar", "zscore", "minmax", "ewm", "abs", "log", "exp", "sqrt", "sign") and len(args) >= 1:
        return kind_of(env, args[0])
    if f in ("clip", "where") and len(args) == 3:
        return wider(kind_of(env, args[0]), wider(kind_of(env, args[1]), kind_of(env, args[2])))
    if f in ("asof", "fill", "paired", "gt", "ge", "lt", "le", "eq", "ne") and len(args) >= 2:
        return wider(kind_of(env, args[0]), kind_of(env, args[1]))
    if f == "as_of" and len(args) == 2:
        return kind_of(env, args[0])
    if f == "latest_revision" and len(args) == 1:
        return STREAM
    if f == "across" and len(args) == 3:
        return STREAM if word(args[2]) in COLLAPSING else PANEL
    if f in ("present", "top", "ever"):
        return UNIVERSE
    raise Unchecked("a call to `%s` in this form" % f)


# --- how far a series can reach ---
#
# Bars for a symbol of a panel run to a fixed moment and not to the
# symbol's own last row. That moment is worked out at compile time as a
# formula in one unknown, the end of the sample. A reach is one of
#     ("sample",)                      the end of the sample
#     ("moved", reach, by)             that much later; negative for earlier
#     ("barred", reach, width, start)  the stamp of the bar of that width
# and a bound is a list of them: the series reaches the latest.


def order(reach):
    """A key that sorts reaches the way the OCaml compiler's built-in
    comparison does: the end of the sample first, then the moved ones,
    then the barred ones, and inside each by its parts from the left."""
    if reach[0] == "sample":
        return (0,)
    if reach[0] == "moved":
        return (1, order(reach[1]), reach[2])
    return (2, order(reach[1]), reach[2], reach[3])


def moved(by, bound):
    out = []
    for reach in bound:
        if reach[0] == "moved":
            total = wrapped(reach[2] + by)
            out.append(reach[1] if total == 0 else ("moved", reach[1], total))
        else:
            out.append(reach if by == 0 else ("moved", reach, by))
    return out


def latest(a, b):
    return sorted(set(a + b), key=order)


def bound_of(env, node):
    """How far the rows of an expression can reach. A number has no rows,
    and neither has a universe as far as this goes: its bound is empty."""
    if node.kind in ("number", "duration"):
        return []
    if node.kind == "var":
        return env.bounds.get(node.text, [])
    if node.kind == "neg":
        return bound_of(env, node.children[0])
    if node.kind == "binop":
        return latest(bound_of(env, node.children[0]), bound_of(env, node.children[1]))
    f, args = node.text, node.children
    if f == "shift" and len(args) == 2:
        return moved(duration_value(env.known, args[1]), bound_of(env, args[0]))
    if f == "lead" and len(args) == 2:
        return moved(wrapped(-duration_value(env.known, args[1])), bound_of(env, args[0]))
    if f in ("rolling", "zscore", "minmax", "ewm", "abs", "log", "exp", "sqrt", "sign") and len(args) >= 1:
        return bound_of(env, args[0])
    if f in ("clip", "where") and len(args) == 3:
        return latest(bound_of(env, args[0]), latest(bound_of(env, args[1]), bound_of(env, args[2])))
    if f in ("gt", "ge", "lt", "le", "eq", "ne") and len(args) == 2:
        return latest(bound_of(env, args[0]), bound_of(env, args[1]))
    # The rows of a + b, so as far as either reaches.
    if f == "paired" and len(args) >= 2:
        return latest(bound_of(env, args[0]), bound_of(env, args[1]))
    if f == "bar" and len(args) >= 3:
        at_start = len(args) == 4 and word(args[3]) == "at_start"
        width = duration_value(env.known, args[1])
        return [("barred", reach, width, at_start) for reach in bound_of(env, args[0])]
    # The result has the rows of the first series, so it reaches as far
    # as that one does.
    if f in ("asof", "as_of", "fill") and len(args) >= 2:
        return bound_of(env, args[0])
    if f == "across" and len(args) >= 1:
        return bound_of(env, args[0])
    return []


def from_panel(env, node):
    """Whether any row of an expression comes from a panel."""
    if node.kind in ("number", "duration"):
        return False
    if node.kind == "var":
        return env.from_panel.get(node.text, False)
    if node.kind == "neg":
        return from_panel(env, node.children[0])
    if node.kind == "binop":
        return from_panel(env, node.children[0]) or from_panel(env, node.children[1])
    f, args = node.text, node.children
    if f in ("shift", "lead", "rolling", "zscore", "minmax", "ewm", "bar", "across", "abs", "log", "exp", "sqrt", "sign") and len(args) >= 1:
        return from_panel(env, args[0])
    if f in ("gt", "ge", "lt", "le", "eq", "ne", "paired") and len(args) >= 2:
        return from_panel(env, args[0]) or from_panel(env, args[1])
    if f in ("clip", "where") and len(args) == 3:
        return from_panel(env, args[0]) or from_panel(env, args[1]) or from_panel(env, args[2])
    if f in ("asof", "as_of", "fill") and len(args) >= 2:
        return from_panel(env, args[0])
    return False


def reach_text(reach):
    """A reach as Python: a timestamp, or None when the sample has no rows."""
    if reach[0] == "sample":
        return END
    if reach[0] == "moved":
        by = reach[2]
        if by >= 0:
            return "hto_rt.later(%s, %s)" % (reach_text(reach[1]), timedelta(by))
        return "hto_rt.later(%s, -%s)" % (reach_text(reach[1]), timedelta(wrapped(-by)))
    return "hto_rt.bar_end(%s, %s%s)" % (
        reach_text(reach[1]), timedelta(reach[2]), ', stamp="at_start"' if reach[3] else "")


def bound_text(bound):
    if not bound:
        raise Unchecked("a bar over a panel that has no rows to reach")
    if len(bound) == 1:
        return reach_text(bound[0])
    return "hto_rt.latest(%s)" % ", ".join(reach_text(reach) for reach in bound)


# --- expressions ---
#
# Python's `+ - * /` and leading minus group the same way as the source's,
# so the same binding strengths apply. One level is added on top: the
# stream a method is called on must be a name or a call, so anything else
# is put in parentheses there.

BINOP_STRENGTH = {"+": 1, "-": 1, "*": 2, "/": 2}
NEG_STRENGTH = 3
RECEIVER_STRENGTH = 4


def expr_at(env, need, node):
    if node.kind == "number":
        return number(node.text)
    if node.kind == "var":
        return py_name(node.text)
    if node.kind == "duration":
        raise Unchecked("a duration used as a value")
    if node.kind == "call":
        return call(env, node)
    if node.kind == "neg":
        inner = node.children[0]
        if kind_of(env, inner) == PANEL:
            return over(env, inner, lambda s: "-" + s(NEG_STRENGTH))
        text = "-" + expr_at(env, NEG_STRENGTH, inner)
        return "(" + text + ")" if NEG_STRENGTH < need else text
    strength = BINOP_STRENGTH[node.text]
    left, right = node.children
    text = over2(env, left, right, lambda x, y: "%s %s %s" % (x(strength), node.text, y(strength + 1)))
    lifted = kind_of(env, node) == PANEL
    return "(" + text + ")" if strength < need and not lifted else text


def over(env, series, body):
    """The pandas for a function of one series. `body` is given a function
    that returns the text of that series at whatever binding strength it
    is asked for. For a stream that is the stream's own expression. For a
    panel it is the lambda's name, and the whole thing is wrapped so that
    it runs once for each symbol."""
    if kind_of(env, series) == PANEL:
        return "hto_rt.each(%s, lambda %s: %s)" % (expr_at(env, 0, series), ONE, body(lambda need: ONE))
    return body(lambda need: expr_at(env, need, series))


def over2(env, a, b, body, reads=False):
    """The same for a function of two series. A number beside a panel
    needs no pairing: it is the same number for every symbol. `reads` says
    that the function takes its rows from the first series alone and only
    looks things up in the second."""
    ka, kb = kind_of(env, a), kind_of(env, b)
    if UNIVERSE in (ka, kb):
        raise Unchecked("a universe used as a series")

    def named(name):
        return lambda need: name

    def plain(node):
        return lambda need: expr_at(env, need, node)

    if ka == PANEL and kb == STREAM and reads:
        return "hto_rt.beside(%s, %s, lambda %s, %s: %s)" % (
            expr_at(env, 0, a), expr_at(env, 0, b), LEFT, RIGHT, body(named(LEFT), named(RIGHT)))
    if (ka == PANEL and kb in (PANEL, STREAM)) or (ka == STREAM and kb == PANEL):
        return "hto_rt.pair(%s, %s, lambda %s, %s: %s)" % (
            expr_at(env, 0, a), expr_at(env, 0, b), LEFT, RIGHT, body(named(LEFT), named(RIGHT)))
    if ka == PANEL:
        return "hto_rt.each(%s, lambda %s: %s)" % (expr_at(env, 0, a), ONE, body(named(ONE), plain(b)))
    if kb == PANEL:
        return "hto_rt.each(%s, lambda %s: %s)" % (expr_at(env, 0, b), ONE, body(plain(a), named(ONE)))
    return body(plain(a), plain(b))


def aggregate(how):
    """The aggregation at the end of a window. `first` and `last` take the
    first and last value that is present, through the runtime module."""
    if how in ("sum", "mean", "min", "max", "count"):
        return ".%s()" % how
    if how == "first":
        return ".apply(hto_rt.first_valid, raw=True)"
    if how == "last":
        return ".apply(hto_rt.last_valid, raw=True)"
    raise Unchecked("an unknown aggregation")


def call(env, node):
    f, args = node.text, node.children
    known = env.known
    # shift moves every row later by d, and lead moves every row earlier.
    # A universe is moved the same way: every membership, later or earlier.
    if f in ("shift", "lead") and len(args) == 2:
        by = ("" if f == "shift" else "-") + timedelta(duration_value(known, args[1]))
        if kind_of(env, args[0]) == UNIVERSE:
            return "hto_rt.move(%s, %s)" % (expr_at(env, 0, args[0]), by)
        return over(env, args[0], lambda s: "%s.shift(freq=%s)" % (s(RECEIVER_STRENGTH), by))
    # A time window in pandas, closed on the right.
    if f == "rolling" and len(args) >= 4:
        centre = "center=True, " if word(args[2]) == "centred" else ""
        least = number(args[4].text) if len(args) == 5 and args[4].kind == "number" else None
        width = timedelta(duration_value(known, args[1]))
        how = word(args[3])

        def body(s):
            def window(counted):
                return '%s.rolling(%s, %sclosed="right"%s)' % (
                    s(RECEIVER_STRENGTH), width, centre,
                    ", min_periods=" + least if least is not None and counted else "")

            # A sum, a mean and a standard deviation go through the runtime
            # module, which works each window out from its own rows; so does
            # a count with a minimum.
            if how == "std":
                return "hto_rt.rolling_std(%s)" % window(True)
            if how == "count" and least is not None:
                return "hto_rt.rolling_count(%s, %s)" % (window(False), least)
            if how in ("sum", "mean"):
                return "hto_rt.rolling_%s(%s)" % (how, window(True))
            return window(True) + aggregate(how)

        return over(env, args[0], body)
    # A panel has its own `bar`, and a stream made from a panel is told
    # how far its bars run.
    if f == "bar" and len(args) >= 3:
        stamp = ', stamp="at_start"' if len(args) == 4 and word(args[3]) == "at_start" else ""
        width = timedelta(duration_value(known, args[1]))
        if kind_of(env, args[0]) == PANEL:
            env.uses_end = True
            return 'hto_rt.bar_panel(%s, %s, "%s", until=%s%s)' % (
                expr_at(env, 0, args[0]), width, word(args[2]), bound_text(bound_of(env, args[0])), stamp)
        until = ""
        if from_panel(env, args[0]):
            env.uses_end = True
            until = ", until=" + bound_text(bound_of(env, args[0]))
        return 'hto_rt.bar(%s, %s, "%s"%s%s)' % (expr_at(env, 0, args[0]), width, word(args[2]), until, stamp)
    if f == "asof" and len(args) >= 2:
        direction = ', direction="forward"' if len(args) == 3 and word(args[2]) == "forward" else ""
        return over2(env, args[0], args[1],
                     lambda a, b: "hto_rt.asof(%s, %s%s)" % (a(0), b(0), direction), reads=True)
    if f == "as_of" and len(args) == 2:
        if kind_of(env, args[0]) == PANEL:
            return "hto_rt.beside(%s, %s, lambda %s, %s: hto_rt.as_of(%s, %s))" % (
                expr_at(env, 0, args[0]), expr_at(env, 0, args[1]), LEFT, RIGHT, LEFT, RIGHT
            )
        return "hto_rt.as_of(%s, %s)" % (expr_at(env, 0, args[0]), expr_at(env, 0, args[1]))
    if f == "latest_revision" and len(args) == 1:
        return "hto_rt.latest_revision(%s)" % expr_at(env, 0, args[0])
    # Two series over a window: the runtime module lines them up as a + b
    # would and works each window out from its own rows.
    if f == "paired" and len(args) >= 5:
        width = timedelta(duration_value(known, args[2]))
        centre = ", centred=True" if word(args[3]) == "centred" else ""
        least = ", at_least=" + number(args[5].text) if len(args) == 6 and args[5].kind == "number" else ""
        how = word(args[4])
        return over2(env, args[0], args[1],
                     lambda a, b: 'hto_rt.paired(%s, %s, %s, "%s"%s%s)' % (a(0), b(0), width, how, centre, least))
    if f in ("zscore", "minmax") and len(args) == 2:
        return over(env, args[0], lambda s: 'hto_rt.%s(%s, "%s")' % (f, s(0), word(args[1])))
    if f == "ewm" and len(args) == 3:
        half = timedelta(duration_value(known, args[1]))
        return over(env, args[0], lambda s: 'hto_rt.ewm(%s, %s, "%s")' % (s(0), half, word(args[2])))
    if f in ("abs", "log", "exp", "sqrt", "sign") and len(args) == 1:
        return over(env, args[0], lambda s: 'hto_rt.unary_math(%s, "%s")' % (s(0), f))
    if f in ("gt", "ge", "lt", "le", "eq", "ne") and len(args) == 2:
        return over2(env, args[0], args[1], lambda x, y: 'hto_rt.cmp_op(%s, %s, "%s")' % (x(0), y(0), f))
    if f == "clip" and len(args) == 3:
        return "hto_rt.clip(%s, %s, %s)" % (
            expr_at(env, 0, args[0]), expr_at(env, 0, args[1]), expr_at(env, 0, args[2])
        )
    if f == "where" and len(args) == 3:
        return "hto_rt.where(%s, %s, %s)" % (
            expr_at(env, 0, args[0]), expr_at(env, 0, args[1]), expr_at(env, 0, args[2])
        )
    if f == "fill" and len(args) == 2:
        return over2(env, args[0], args[1],
                     lambda s, x: "%s.fillna(%s)" % (s(RECEIVER_STRENGTH), x(0)), reads=True)
    if f == "across" and len(args) == 3:
        return 'hto_rt.across(%s, %s, "%s")' % (expr_at(env, 0, args[0]), expr_at(env, 0, args[1]), word(args[2]))
    if f in ("present", "ever") and len(args) == 1:
        return "hto_rt.%s(%s)" % (f, expr_at(env, 0, args[0]))
    if f == "top" and len(args) == 2 and args[1].kind == "number":
        return "hto_rt.top(%s, %s)" % (expr_at(env, 0, args[0]), number(args[1].text))
    raise Unchecked("a call to `%s` in this form" % f)


def used_vars(node):
    """Source names referenced in value positions of `node`, skipping mode words."""
    if node.kind in ("number", "duration"):
        return []
    if node.kind == "var":
        return [node.text]
    if node.kind == "neg":
        return used_vars(node.children[0])
    if node.kind == "binop":
        return used_vars(node.children[0]) + used_vars(node.children[1])
    f, args = node.text, node.children
    if f in ("shift", "lead", "rolling", "bar", "zscore", "minmax", "ewm", "present", "ever", "top", "latest_revision", "abs", "log", "exp", "sqrt", "sign") and len(args) >= 1:
        return used_vars(args[0])
    if f in ("asof", "as_of", "fill", "across", "paired", "gt", "ge", "lt", "le", "eq", "ne") and len(args) >= 2:
        return used_vars(args[0]) + used_vars(args[1])
    if f in ("clip", "where") and len(args) == 3:
        return used_vars(args[0]) + used_vars(args[1]) + used_vars(args[2])
    return []


def with_frees(freeable, stmts):
    """Free each non-output panel or universe right after the last statement
    that reads it, unless that statement is the final one before return."""
    n = len(stmts)
    last_use = {}
    for i, (_, used) in enumerate(stmts):
        for x in used:
            last_use[x] = i
    dead_at = [[] for _ in range(n)]
    for name in freeable:
        i = last_use.get(name)
        if i is not None and i < n - 1:
            dead_at[i].append(py_name(name))
    out = []
    for i, (line, _) in enumerate(stmts):
        out.append(line)
        if dead_at[i]:
            out.append("    del " + ", ".join(dead_at[i]))
    return out


# --- the program ---

HEADER = [
    "# change the .hto file and compile it again.",
    "#",
    "# Every feature below was type checked to depend only on data that was",
    "# available at or before its own timestamp, given the lags declared for",
    "# the inputs. Labels are allowed to look ahead.",
    "#",
    "# A stream is a pandas Series indexed by timestamps. A panel is a dict",
    "# from symbol to such a Series. A universe is a dict from symbol to the",
    "# DatetimeIndex of the bars at which that symbol is a member.",
    "import pandas as pd",
    "",
    "import hto_rt",
    "",
    "",
]


def program(source, checked):
    """The Python for a checked program. `source` is the name of the .hto
    file, for the comment at the top. `checked` is what
    checker.checked_program returns."""
    env = Env()
    params, series_params, checks, body, freeable, features, labels = [], [], [], [], [], [], []

    def bind(name, value, reach, panel):
        if value[0] == "duration":
            return
        env.kinds[name] = value[0]
        env.bounds[name] = reach
        env.from_panel[name] = panel

    for decl, value in checked:
        name = decl["name"]
        if decl["word"] == "input":
            param = py_name(name)
            params.append(param)
            if value[0] in (STREAM, PANEL, UNIVERSE, BITEMPORAL):
                bar = "None" if value[1] is None else timedelta(value[1])
                checks.append('    %s = hto_rt.as_%s("%s", %s, bar=%s)' % (param, value[0], name, param, bar))
            if value[0] in (STREAM, PANEL):
                series_params.append(param)
            if value[0] in (PANEL, UNIVERSE):
                freeable.append(name)
            # An input stream or panel reaches the end of the sample.
            bind(name, value, [("sample",)] if value[0] in (STREAM, PANEL) else [], value[0] == PANEL)
            continue
        node = decl["body"]
        if decl["word"] == "let" and value[0] == "duration":
            # A duration is used up at compile time: every place that
            # takes one gets its value written in. Nothing is emitted.
            if node.kind == "duration":
                env.known[name] = node.value
            elif node.kind == "var" and node.text in env.known:
                env.known[name] = env.known[node.text]
            continue
        body.append(("    %s = %s" % (py_name(name), expr_at(env, 0, node)), used_vars(node)))
        if decl["word"] == "let" and value[0] in (PANEL, UNIVERSE):
            freeable.append(name)
        elif decl["word"] == "feature":
            features.append(name)
        elif decl["word"] == "label":
            labels.append(name)
        bind(name, value, bound_of(env, node), from_panel(env, node))

    def outputs(names):
        return "{" + ", ".join('"%s": %s' % (n, py_name(n)) for n in names) + "}"

    lines = ["# Generated by htoc %s from %s. Do not edit this file:" % (VERSION, source)]
    lines += HEADER
    lines.append("def run(%s):" % ", ".join(params))
    # The end of the sample is read off the inputs as they arrive, before
    # the checks, and only by a program that lays out bars for a panel.
    if env.uses_end:
        lines.append("    %s = hto_rt.end_of_sample(%s)" % (END, ", ".join(series_params)))
    lines += checks + with_frees(freeable, body)
    lines += [
        "    return {",
        '        "features": %s,' % outputs(features),
        '        "labels": %s,' % outputs(labels),
        "    }",
    ]
    return "\n".join(lines) + "\n"


def compile_text(src, source, base_dir=None, source_path=None):
    """The Python for a program given as text. Raises what the lexer, the
    parser or the checker raises for a program that is refused."""
    return program(
        source,
        checker.checked_program(parser.Parser(src).program(), base_dir=base_dir, source_path=source_path),
    )


def run(path):
    """Return (stdout_text, stderr_text, exit_code), like `htoc <file>`."""
    with open(path, "rb") as f:
        src = f.read().decode("latin-1")
    try:
        return compile_text(src, os.path.basename(path), base_dir=os.path.dirname(os.path.abspath(path)), source_path=path), "", 0
    except (lexer.LexError, parser.SyntaxProblem, checker.CheckProblem) as e:
        return "", "%s:%d:%d: error: %s\n" % (path, e.line, e.col, e.message), 1

