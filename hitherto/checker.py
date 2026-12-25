"""The type checker of the Python compiler.

It is built on the parser in this package and written directly from the
rules, with Python's unbounded integers and explicit clamping where the
checker of the OCaml compiler uses saturating 64-bit arithmetic.
scripts/diff_check.py compares the two.

Output matches `htoc --check`: one "keyword name : type" line per
declaration. On the first error nothing is printed to stdout, the
message goes to stderr as "file:line:col: error: message", and the exit
code is 1.

Rules covered so far:
    a number is a Num, a duration literal is a Duration whose value is known
    a name has the type it was defined with, and may be defined only once
    arithmetic      numbers and streams only; two streams need one grid, later lag wins
    shift(s, d)     s a stream, d a duration known at compile time: lag minus d
    lead(s, d)      lag plus d
    rolling(s, w, trailing, f)   lag unchanged
    rolling(s, w, centred, f)    lag plus half of w, rounded up; on a bar grid,
                                 lag plus the whole bars that fit in half of w
    bar(s, d, f)                 grid becomes bar d, lag unchanged
    bar(s, d, f, at_start)       grid becomes bar d, lag plus d
    let x : T = e   same kind and grid, and the lag of e at most the declared lag
    feature         a stream with lag of zero or less
    label           a stream
    asof(a, b)                   grid of a, the later of the two lags
    asof(a, b, forward)          grid of a, lag future
    as_of(c, b)                  b a Bitemporal: grid of c, the later of its lag and zero
    on a bar grid, a shift, a lead and a window must be a whole number of bars
    zscore(s, expanding)         lag unchanged
    zscore(s, full_sample)       lag future
    minmax(s, expanding)         lag unchanged
    minmax(s, full_sample)       lag future
    fill(s, x)                   s a stream and x a number: grid, lag and causes of s
    fill(s, b)                   two streams on one grid: the later lag, as for a sum
    across(p, u, mode)           a panel and a universe on one bar grid: the later lag;
                                 a panel for rank, demean and zscore, a stream for
                                 mean, sum and count
    present(p), top(p, n)        a panel on a bar grid: a universe with the panel's lag
    ever(p)                      a panel on a bar grid: a universe with lag future
    rolling(s, w, mode, f, n)    n a whole number from 1 to 999999999, written out:
                                 the same grid and lag as without it

Lag errors have a title line and indented lines under it: what was
found, each cause, and a hint.

Causes. Every stream also carries the list of steps that raised its lag,
earliest first, each with a hint, and a rejected feature or annotation
prints them:
    an input or annotation that states a lag above what the program accounts for
    lead, a centred window and a start-stamped bar, when they add more than zero
        to a finite lag
    a forward asof and a full-sample zscore, always
    combining two streams keeps the causes of the later one, or of both when equal
"""

from . import lexer, parser

INT64_MAX = 2**63 - 1
INT64_MIN = -(2**63)
FUTURE = "future"  # a lag with no finite bound
ZSCORE_MODES = ("expanding", "full_sample")
EWM_AGGS = ("mean", "std")
PAIR_AGGS = ("cov", "corr", "beta")
ASOF_DIRECTIONS = ("backward", "forward")
AGGREGATIONS = ("sum", "mean", "std", "min", "max", "first", "last", "count")
WINDOW_MODES = ("trailing", "centred")
BAR_STAMPS = ("at_end", "at_start")
ACROSS_MODES = ("rank", "demean", "zscore", "mean", "sum", "count")
ONE_NUMBER_PER_BAR = ("mean", "sum", "count")  # these give a stream, the rest a panel
UNARY_MATH = ("abs", "log", "exp", "sqrt", "sign")
CMP_OPS = ("gt", "ge", "lt", "le", "eq", "ne")


class CheckProblem(Exception):
    def __init__(self, at, message):
        super().__init__(message)
        self.line, self.col = at
        self.message = message


# A checked value is a tuple:
#   ("num",)  |  ("duration", ns_or_None)  |  (kind, bar_ns_or_None, lag, causes)
# where kind is "stream", "panel" or "universe", lag is an int number of
# nanoseconds or FUTURE, and causes is a tuple of (line, hint) pairs: what
# raised the lag and where, and what to do about it.
#
# A panel is one stream for each symbol. Every function below gives a panel
# the grid, lag and causes it would give a stream, and says panel where it
# would have said stream. Where two series meet, the answer is a panel if
# either of them is. A universe can be moved by `shift` and `lead` and by
# nothing else yet.
SERIES = ("stream", "panel")
TIMED = ("stream", "panel", "universe")
TYPE_WORD = {"stream": "Stream", "panel": "Panel", "universe": "Universe"}


def together(a, b):
    """The kind of two series combined symbol by symbol."""
    return "panel" if "panel" in (a[0], b[0]) else "stream"



def clamp(lag):
    """Bring an exact lag back into what the real checker can represent."""
    if lag == FUTURE or lag > INT64_MAX:
        return FUTURE
    return max(lag, INT64_MIN)


def lag_at_most(a, b):
    if b == FUTURE:
        return True
    if a == FUTURE:
        return False
    return a <= b


def lag_text(lag):
    return FUTURE if lag == FUTURE else parser.duration_text(lag)


def signed_lag_text(lag):
    """A lag as it appears in a message: +5ms, -1s, 0s, or `future` in backticks."""
    if lag == FUTURE:
        return "`future`"
    if lag > 0:
        return "+" + parser.duration_text(lag)
    return parser.duration_text(lag)


def grid_text(bar_ns):
    return "event" if bar_ns is None else "bar " + parser.duration_text(bar_ns)


def type_text(value):
    if value[0] == "num":
        return "Num"
    if value[0] == "duration":
        return "Duration"
    if value[0] == "bitemporal":
        return "Bitemporal[%s]" % grid_text(value[1])
    return "%s[%s, lag %s]" % (TYPE_WORD[value[0]], grid_text(value[1]), lag_text(value[2]))


def kind_name(value):
    return {"num": "Num", "duration": "Duration", "bitemporal": "Bitemporal"}.get(value[0], value[0])


def from_declared(struct, at):
    if struct[0] == "num":
        return ("num",)
    if struct[0] == "duration":
        return ("duration", None)
    if struct[1] is not None and struct[1] <= 0:
        raise CheckProblem(at, "a bar grid needs a width longer than zero")
    if struct[0] == "bitemporal":
        return ("bitemporal", struct[1], FUTURE, ())
    if struct[0] == "universe" and struct[1] is None:
        raise CheckProblem(at, "a universe needs a bar grid, such as `bar 1min`")
    return (struct[0], struct[1], struct[2], ())


def placed(node, what):
    """The start of a cause line: what was written and where its name is."""
    line, col = node.name_span[0]
    return "%s at %d:%d" % (what, line, col)


def with_raise(stream, amount, step, hint):
    """The stream's causes after a step that adds `amount` to its lag."""
    if stream[2] == FUTURE or amount <= 0:
        return stream[3]
    return stream[3] + ((step + " adds " + signed_lag_text(amount), hint),)


def causes_of_later(left, right):
    left_wins = not lag_at_most(left[2], right[2])
    right_wins = not lag_at_most(right[2], left[2])
    if left_wins:
        return left[3]
    if right_wins:
        return right[3]
    merged = list(left[3])
    for pair in right[3]:
        if pair not in merged:
            merged.append(pair)
    return tuple(merged)


def cause_text(causes, hints):
    """The indented lines under a lag error: each cause, then its hint if wanted."""
    out = []
    for line, hint in causes:
        out.append("\n  cause : " + line)
        if hints:
            out.append("\n  hint  : " + hint)
    return "".join(out)


def one_of(words):
    quoted = ["`%s`" % w for w in words]
    if len(quoted) == 1:
        return quoted[0]
    return ", ".join(quoted[:-1]) + " or " + quoted[-1]


def later(lag, by):
    """A lag moved later by `by` nanoseconds (earlier when negative)."""
    return FUTURE if lag == FUTURE else clamp(lag + by)


def _check_not_bitemporal(at, value):
    if value[0] == "bitemporal":
        raise CheckProblem(
            at,
            "restatement bias: a Bitemporal series cannot be used directly without resolving its knowledge time\n"
            "  hint  : use `as_of(clock, ...)` for point-in-time values",
        )


def need_series(fname, position, node, value):
    _check_not_bitemporal(node.start, value)
    if value[0] not in SERIES:
        raise CheckProblem(
            node.start,
            "the %s argument of `%s` must be a stream or a panel, but this is a %s"
            % (position, fname, kind_name(value)),
        )


def need_movable(fname, position, node, value):
    _check_not_bitemporal(node.start, value)
    if value[0] not in TIMED:
        raise CheckProblem(
            node.start,
            "the %s argument of `%s` must be a stream, a panel or a universe, but this is a %s"
            % (position, fname, kind_name(value)),
        )


def need_duration(fname, position, what, node, value):
    if value[0] != "duration":
        raise CheckProblem(
            node.start,
            "the %s argument of `%s` must be a duration, but this is a %s"
            % (position, fname, kind_name(value)),
        )
    if value[1] is None:
        raise CheckProblem(
            node.start,
            "the %s in `%s` must be known when the program is compiled, such as `5s`"
            % (what, fname),
        )
    return value[1]


def need_positive(fname, what, node, amount):
    if amount <= 0:
        raise CheckProblem(
            node.start, "the %s in `%s` must be longer than zero" % (what, fname)
        )


def need_whole_bars(fname, what, node, bar_ns, amount):
    if bar_ns is not None and amount % bar_ns != 0:
        raise CheckProblem(
            node.start,
            "on grid `bar %s`, the %s in `%s` must be a whole number of bars, but %s is not"
            % (parser.duration_text(bar_ns), what, fname, parser.duration_text(amount)),
        )


def need_word(fname, position, what, allowed, node):
    if node.kind != "var":
        raise CheckProblem(
            node.start,
            "the %s argument of `%s` must be %s: %s" % (position, fname, what, one_of(allowed)),
        )
    if node.text not in allowed:
        raise CheckProblem(
            node.start, "`%s` is not %s: use %s" % (node.text, what, one_of(allowed))
        )
    return node.text


def need_count(fname, position, what, example, node):
    """A count written in the program: digits only, and from 1 to 999999999."""
    text = node.text if node.kind == "number" else ""
    if not (text.isdigit() and 1 <= int(text) <= 999999999):
        raise CheckProblem(
            node.start,
            "the %s argument of `%s` must be %s: a whole number from 1 to 999999999, such as `%s`"
            % (position, fname, what, example),
        )


def need_min_count(fname, node):
    """The fewest values a window may hold."""
    need_count(fname, "fifth", "a minimum count", "10", node)


def need_kind(kind, fname, position, node, value):
    if value[0] != kind:
        raise CheckProblem(
            node.start,
            "the %s argument of `%s` must be a %s, but this is a %s"
            % (position, fname, kind, kind_name(value)),
        )


def need_bar_panel(fname, node, value):
    """What a universe is built from: a panel, and on a bar grid."""
    need_kind("panel", fname, "first", node, value)
    if value[1] is None:
        raise CheckProblem(
            node.start,
            "`%s` needs a panel on a bar grid, and this one is on the event grid: use `bar` first"
            % fname,
        )


def check_expr(env, node):
    if node.kind == "number":
        return ("num",)
    if node.kind == "duration":
        return ("duration", node.value)
    if node.kind == "var":
        if node.text not in env:
            raise CheckProblem(node.start, "unknown name `%s`" % node.text)
        return env[node.text][0]
    if node.kind == "neg":
        (inner,) = node.children
        value = check_expr(env, inner)
        _check_not_bitemporal(inner.start, value)
        if value[0] == "duration":
            raise CheckProblem(inner.start, "a Duration cannot be used in arithmetic")
        if value[0] == "universe":
            raise CheckProblem(inner.start, "a universe cannot be used in arithmetic")
        return value
    if node.kind == "binop":
        return check_arithmetic(env, node)
    name = node.text
    if name == "shift":
        return check_moved(env, node, -1)
    if name == "lead":
        return check_moved(env, node, +1)
    if name == "rolling":
        return check_rolling(env, node)
    if name == "paired":
        return check_paired(env, node)
    if name == "bar":
        return check_bar(env, node)
    if name == "asof":
        return check_asof(env, node)
    if name == "as_of":
        return check_as_of(env, node)
    if name == "latest_revision":
        return check_latest_revision(env, node)
    if name in UNARY_MATH:
        return check_unary_math(env, node)
    if name in CMP_OPS:
        return check_cmp(env, node)
    if name in ("clip", "where"):
        return check_ternary(env, node)
    if name in ("zscore", "minmax"):
        return check_scaled(env, node)
    if name == "ewm":
        return check_ewm(env, node)
    if name == "fill":
        return check_fill(env, node)
    if name == "across":
        return check_across(env, node)
    if name in ("present", "top", "ever"):
        return check_members(env, node)
    # This points at the function's name. node.start would be wrong for a
    # call written inside parentheses, whose span starts at the bracket.
    raise CheckProblem(
        node.name_span[0],
        "unknown function `%s`\n"
        "  hint  : the functions are `shift`, `lead`, `rolling`, `paired`, `bar`, `asof`, `zscore`, "
        "`minmax`, `ewm`, `fill`, `across`, `present`, `top` and `ever`" % name,
    )


def check_as_of(env, node):
    """as_of(clock, bitemporal): point-in-time resolution of a Bitemporal series.

    A row at t reads the revisions published by t, so it is known at t at
    the earliest, however early its clock was: the later of the clock's lag
    and zero."""
    if len(node.children) != 2:
        raise CheckProblem(
            node.start,
            "`as_of` takes 2 arguments (a clock stream/panel and a Bitemporal series), but got %d"
            % len(node.children),
        )
    clock_node, bt_node = node.children
    clock = check_expr(env, clock_node)
    bt = check_expr(env, bt_node)
    need_series("as_of", "first", clock_node, clock)
    need_kind("bitemporal", "as_of", "second", bt_node, bt)
    if lag_at_most(0, clock[2]):
        return clock
    return (clock[0], clock[1], 0, ())


def check_latest_revision(env, node):
    """latest_revision(bitemporal): final restated value per event_ts (lag `future`)."""
    if len(node.children) != 1:
        raise CheckProblem(
            node.start,
            "`latest_revision` takes 1 argument (a Bitemporal series), but got %d"
            % len(node.children),
        )
    bt_node = node.children[0]
    bt = check_expr(env, bt_node)
    need_kind("bitemporal", "latest_revision", "first", bt_node, bt)
    line = placed(node, "latest_revision(...)") + " uses revisions published after the event timestamp"
    hint = "use `as_of(clock, ...)` for point-in-time values"
    return ("stream", bt[1], FUTURE, ((line, hint),))


def check_unary_math(env, node):
    fname = node.text
    if len(node.children) != 1:
        raise CheckProblem(
            node.start,
            "`%s` takes 1 argument (a number, stream or panel), but got %d"
            % (fname, len(node.children)),
        )
    arg_node = node.children[0]
    val = check_expr(env, arg_node)
    _check_not_bitemporal(arg_node.start, val)
    if val[0] not in ("num", "stream", "panel"):
        raise CheckProblem(
            arg_node.start,
            "the argument of `%s` must be a number, a stream or a panel, but this is a %s"
            % (fname, kind_name(val)),
        )
    return val


def check_cmp(env, node):
    fname = node.text
    if len(node.children) != 2:
        raise CheckProblem(
            node.start,
            "`%s` takes 2 arguments (two numbers, streams or panels), but got %d"
            % (fname, len(node.children)),
        )
    a_node, b_node = node.children
    a = check_expr(env, a_node)
    b = check_expr(env, b_node)
    for nd, v in ((a_node, a), (b_node, b)):
        _check_not_bitemporal(nd.start, v)
        if v[0] not in ("num", "stream", "panel"):
            raise CheckProblem(
                nd.start,
                "arguments of `%s` must be numbers, streams or panels, but this is a %s"
                % (fname, kind_name(v)),
            )
    if a[0] == "num":
        return b
    if b[0] == "num":
        return a
    if a[1] != b[1]:
        raise CheckProblem(
            node.start,
            "the two arguments of `%s` are on different grids, `%s` and `%s`"
            % (fname, grid_text(a[1]), grid_text(b[1])),
        )
    lag = b[2] if lag_at_most(a[2], b[2]) else a[2]
    return (together(a, b), a[1], lag, causes_of_later(a, b))


def check_ternary(env, node):
    fname = node.text
    if len(node.children) != 3:
        raise CheckProblem(
            node.start,
            "`%s` takes 3 arguments, but got %d" % (fname, len(node.children)),
        )
    a_node, b_node, c_node = node.children
    a = check_expr(env, a_node)
    b = check_expr(env, b_node)
    c = check_expr(env, c_node)
    for nd, v in ((a_node, a), (b_node, b), (c_node, c)):
        _check_not_bitemporal(nd.start, v)
        if v[0] not in ("num", "stream", "panel"):
            raise CheckProblem(
                nd.start,
                "arguments of `%s` must be numbers, streams or panels, but this is a %s"
                % (fname, kind_name(v)),
            )
    series = [v for v in (a, b, c) if v[0] in SERIES]
    if not series:
        return ("num",)
    grid = series[0][1]
    for s in series[1:]:
        if s[1] != grid:
            raise CheckProblem(
                node.start,
                "arguments of `%s` are on different grids, `%s` and `%s`"
                % (fname, grid_text(grid), grid_text(s[1])),
            )
    out = series[0]
    for s in series[1:]:
        lag = s[2] if lag_at_most(out[2], s[2]) else out[2]
        out = (together(out, s), grid, lag, causes_of_later(out, s))
    return out


def check_arithmetic(env, node):
    left_node, right_node = node.children
    left = check_expr(env, left_node)
    right = check_expr(env, right_node)
    for side_node, side in ((left_node, left), (right_node, right)):
        _check_not_bitemporal(side_node.start, side)
        if side[0] == "duration":
            raise CheckProblem(side_node.start, "a Duration cannot be used in arithmetic")
    for side_node, side in ((left_node, left), (right_node, right)):
        if side[0] == "universe":
            raise CheckProblem(side_node.start, "a universe cannot be used in arithmetic")
    if left[0] == "num":
        return right
    if right[0] == "num":
        return left
    if left[1] != right[1]:
        raise CheckProblem(
            node.start,
            "the two sides of `%s` are on different grids, `%s` and `%s`: bring them to one "
            "grid with `bar` or `asof` first" % (node.text, grid_text(left[1]), grid_text(right[1])),
        )
    lag = right[2] if lag_at_most(left[2], right[2]) else left[2]
    return (together(left, right), left[1], lag, causes_of_later(left, right))


def check_moved(env, node, direction):
    """shift (direction -1) and lead (direction +1)."""
    fname = node.text
    if len(node.children) != 2:
        raise CheckProblem(
            node.start,
            "`%s` takes 2 arguments (a stream and a duration), but got %d"
            % (fname, len(node.children)),
        )
    stream_node, amount_node = node.children
    stream = check_expr(env, stream_node)
    amount_value = check_expr(env, amount_node)
    need_movable(fname, "first", stream_node, stream)
    amount = need_duration(fname, "second", "amount", amount_node, amount_value)
    need_whole_bars(fname, "amount", amount_node, stream[1], amount)
    causes = stream[3]
    if direction > 0:
        text = "%s(..., %s)" % (fname, parser.duration_text(amount))
        hint = "shift the result back by %s, or make this a `label`" % (
            parser.duration_text(amount)
        )
        causes = with_raise(stream, amount, placed(node, text), hint)
    return (stream[0], stream[1], later(stream[2], direction * amount), causes)


def check_rolling(env, node):
    fname = "rolling"
    if len(node.children) not in (4, 5):
        raise CheckProblem(
            node.start,
            "`rolling` takes 4 or 5 arguments (a stream, a window, a window mode, an "
            "aggregation and an optional minimum count), but got %d" % len(node.children),
        )
    stream_node, window_node, mode_node, how_node = node.children[:4]
    stream = check_expr(env, stream_node)
    window_value = check_expr(env, window_node)
    need_series(fname, "first", stream_node, stream)
    window = need_duration(fname, "second", "window", window_node, window_value)
    need_positive(fname, "window", window_node, window)
    need_whole_bars(fname, "window", window_node, stream[1], window)
    mode = need_word(fname, "third", "a window mode", WINDOW_MODES, mode_node)
    need_word(fname, "fourth", "an aggregation", AGGREGATIONS, how_node)
    for least_node in node.children[4:]:
        need_min_count(fname, least_node)
    lag = stream[2]
    causes = stream[3]
    if mode == "centred":
        if stream[1] is None:
            reach = -(-window // 2)  # half the window, rounded up
        else:
            reach = stream[1] * ((window // 2) // stream[1])  # the last whole bar within half
        lag = later(lag, reach)
        text = "rolling(..., %s, centred, ...)" % parser.duration_text(window)
        hint = "use `trailing`, or shift the input back by %s" % parser.duration_text(reach)
        causes = with_raise(stream, reach, placed(node, text), hint)
    return (stream[0], stream[1], lag, causes)


def check_paired(env, node):
    """paired(a, b, w, mode, how, n): the covariance, correlation or beta
    of two series over a window, from the timestamps at which both have a
    value. Its rows are those of a + b, and like a + b it is known once
    both sides are; a centred window then adds half of itself, as it does
    for `rolling`."""
    fname = "paired"
    if len(node.children) not in (5, 6):
        raise CheckProblem(
            node.start,
            "`paired` takes 5 or 6 arguments (two streams, a window, a window mode, a pair "
            "aggregation and an optional minimum count), but got %d" % len(node.children),
        )
    left_node, right_node, window_node, mode_node, how_node = node.children[:5]
    left = check_expr(env, left_node)
    right = check_expr(env, right_node)
    window_value = check_expr(env, window_node)
    need_series(fname, "first", left_node, left)
    need_series(fname, "second", right_node, right)
    if left[1] != right[1]:
        raise CheckProblem(
            node.start,
            "the two series of `paired` are on different grids, `%s` and `%s`: bring them to one "
            "grid with `bar` or `asof` first" % (grid_text(left[1]), grid_text(right[1])),
        )
    window = need_duration(fname, "third", "window", window_node, window_value)
    need_positive(fname, "window", window_node, window)
    need_whole_bars(fname, "window", window_node, left[1], window)
    mode = need_word(fname, "fourth", "a window mode", WINDOW_MODES, mode_node)
    need_word(fname, "fifth", "a pair aggregation", PAIR_AGGS, how_node)
    for least_node in node.children[5:]:
        need_count(fname, "sixth", "a minimum count", "10", least_node)
    lag = right[2] if lag_at_most(left[2], right[2]) else left[2]
    both = (together(left, right), left[1], lag, causes_of_later(left, right))
    if mode == "centred":
        if left[1] is None:
            reach = -(-window // 2)  # half the window, rounded up
        else:
            reach = left[1] * ((window // 2) // left[1])  # the last whole bar within half
        text = "paired(..., %s, centred, ...)" % parser.duration_text(window)
        hint = "use `trailing`, or shift the inputs back by %s" % parser.duration_text(reach)
        return (both[0], both[1], later(lag, reach), with_raise(both, reach, placed(node, text), hint))
    return both


def check_bar(env, node):
    fname = "bar"
    if len(node.children) not in (3, 4):
        raise CheckProblem(
            node.start,
            "`bar` takes 3 or 4 arguments (a stream, a width, an aggregation and an optional "
            "bar stamp), but got %d" % len(node.children),
        )
    stream_node, width_node, how_node = node.children[:3]
    stream = check_expr(env, stream_node)
    width_value = check_expr(env, width_node)
    need_series(fname, "first", stream_node, stream)
    width = need_duration(fname, "second", "width", width_node, width_value)
    need_positive(fname, "width", width_node, width)
    old = stream[1]
    if old is not None and width % old != 0:
        raise CheckProblem(
            width_node.start,
            "rows on grid `bar %s` cannot be grouped into bars of %s: the new width must be a "
            "whole number of the old bars"
            % (parser.duration_text(old), parser.duration_text(width)),
        )
    need_word(fname, "third", "an aggregation", AGGREGATIONS, how_node)
    lag = stream[2]
    causes = stream[3]
    if len(node.children) == 4:
        stamp = need_word(fname, "fourth", "a bar stamp", BAR_STAMPS, node.children[3])
        if stamp == "at_start":
            lag = later(lag, width)
            text = "bar(..., %s, ..., at_start)" % parser.duration_text(width)
            hint = "stamp bars at their end time, which is the default here"
            causes = with_raise(stream, width, placed(node, text), hint)
    return (stream[0], width, lag, causes)


def check_asof(env, node):
    fname = "asof"
    if len(node.children) not in (2, 3):
        raise CheckProblem(
            node.start,
            "`asof` takes 2 or 3 arguments (two streams and an optional direction), but got %d"
            % len(node.children),
        )
    left_node, right_node = node.children[:2]
    left = check_expr(env, left_node)
    right = check_expr(env, right_node)
    need_series(fname, "first", left_node, left)
    need_series(fname, "second", right_node, right)
    direction = "backward"
    if len(node.children) == 3:
        direction = need_word(fname, "third", "a direction", ASOF_DIRECTIONS, node.children[2])
    causes = causes_of_later(left, right)
    if direction == "forward":
        line = placed(node, "asof(..., forward)") + " reads the next row, however far ahead"
        hint = "use `backward`, which is the default here"
        return (together(left, right), left[1], FUTURE, causes + ((line, hint),))
    lag = right[2] if lag_at_most(left[2], right[2]) else left[2]
    return (together(left, right), left[1], lag, causes)


def check_scaled(env, node):
    """zscore and minmax. Both measure each value against the rows so far
    or against every row of the sample, and the second is the future."""
    fname = node.text
    if len(node.children) != 2:
        raise CheckProblem(
            node.start,
            "`%s` takes 2 arguments (a stream and a %s mode), but got %d"
            % (fname, fname, len(node.children)),
        )
    stream_node, mode_node = node.children
    stream = check_expr(env, stream_node)
    need_series(fname, "first", stream_node, stream)
    mode = need_word(fname, "second", "a %s mode" % fname, ZSCORE_MODES, mode_node)
    if mode == "expanding":
        return stream
    line = placed(node, "%s(..., full_sample)" % fname) + " uses the whole sample"
    return (stream[0], stream[1], FUTURE, stream[3] + ((line, "use `expanding`"),))


def check_ewm(env, node):
    """ewm(s, halflife, mean | std): exponentially weighted mean or spread
    over the rows at or before each timestamp. Causal, so grid, lag and
    causes are unchanged."""
    fname = "ewm"
    if len(node.children) != 3:
        raise CheckProblem(
            node.start,
            "`ewm` takes 3 arguments (a stream, a halflife and an ewm aggregation), but got %d"
            % len(node.children),
        )
    stream_node, half_node, how_node = node.children
    stream = check_expr(env, stream_node)
    half_value = check_expr(env, half_node)
    need_series(fname, "first", stream_node, stream)
    halflife = need_duration(fname, "second", "halflife", half_node, half_value)
    need_positive(fname, "halflife", half_node, halflife)
    need_word(fname, "third", "an ewm aggregation", EWM_AGGS, how_node)
    return stream


def check_fill(env, node):
    if len(node.children) != 2:
        raise CheckProblem(
            node.start,
            "`fill` takes 2 arguments (a stream, and a number or a stream), but got %d"
            % len(node.children),
        )
    stream_node, other_node = node.children
    stream = check_expr(env, stream_node)
    need_series("fill", "first", stream_node, stream)
    other = check_expr(env, other_node)
    if other[0] == "num":
        return stream
    if other[0] not in SERIES:
        raise CheckProblem(
            other_node.start,
            "the second argument of `fill` must be a number, a stream or a panel, but this is a %s"
            % kind_name(other),
        )
    if stream[1] != other[1]:
        raise CheckProblem(
            node.start,
            "the two arguments of `fill` are on different grids, `%s` and `%s`: bring them to one "
            "grid with `bar` or `asof` first" % (grid_text(stream[1]), grid_text(other[1])),
        )
    lag = other[2] if lag_at_most(stream[2], other[2]) else stream[2]
    return (together(stream, other), stream[1], lag, causes_of_later(stream, other))


def check_across(env, node):
    """across(panel, universe, mode): the members compared with one another at
    each bar. It is as late as the later of the values and the membership."""
    if len(node.children) != 3:
        raise CheckProblem(
            node.start,
            "`across` takes 3 arguments (a panel, a universe and an across mode), but got %d"
            % len(node.children),
        )
    panel_node, universe_node, mode_node = node.children
    panel = check_expr(env, panel_node)
    universe = check_expr(env, universe_node)
    need_kind("panel", "across", "first", panel_node, panel)
    need_kind("universe", "across", "second", universe_node, universe)
    if panel[1] != universe[1]:
        raise CheckProblem(
            node.start,
            "the panel and the universe in `across` are on different grids, `%s` and `%s`: bring "
            "the panel to the universe's grid with `bar` first"
            % (grid_text(panel[1]), grid_text(universe[1])),
        )
    mode = need_word("across", "third", "an across mode", ACROSS_MODES, mode_node)
    lag = universe[2] if lag_at_most(panel[2], universe[2]) else panel[2]
    kind = "stream" if mode in ONE_NUMBER_PER_BAR else "panel"
    return (kind, panel[1], lag, causes_of_later(panel, universe))


def check_members(env, node):
    """present(panel), top(panel, n) and ever(panel): a universe read off a
    panel. The first two are known when the panel is. The third is every
    symbol the sample ever shows, which is only known at its end."""
    fname = node.text
    if fname == "top":
        if len(node.children) != 2:
            raise CheckProblem(
                node.start,
                "`top` takes 2 arguments (a panel and a count of symbols), but got %d"
                % len(node.children),
            )
    elif len(node.children) != 1:
        raise CheckProblem(
            node.start, "`%s` takes 1 argument (a panel), but got %d" % (fname, len(node.children))
        )
    panel_node = node.children[0]
    panel = check_expr(env, panel_node)
    need_bar_panel(fname, panel_node, panel)
    if fname == "top":
        need_count("top", "second", "a count of symbols", "100", node.children[1])
    if fname != "ever":
        return ("universe", panel[1], panel[2], panel[3])
    line = placed(node, "ever(...)") + " uses the whole sample"
    hint = "use `present`, which lists the symbols that have a value at each bar"
    return ("universe", panel[1], FUTURE, panel[3] + ((line, hint),))


def check_annotation(name, decl, value):
    at = decl["type_span"][0]
    declared = from_declared(decl["type_struct"], at)
    if declared[0] != value[0]:
        raise CheckProblem(
            at,
            "`%s` is declared as a %s, but its value is a %s"
            % (name, kind_name(declared), kind_name(value)),
        )
    if declared[0] not in TIMED:
        return value
    if declared[1] != value[1]:
        raise CheckProblem(
            at,
            "`%s` is declared on grid `%s`, but its value is on grid `%s`"
            % (name, grid_text(declared[1]), grid_text(value[1])),
        )
    if not lag_at_most(value[2], declared[2]):
        if value[2] == FUTURE:
            advice = "leave the annotation off: a declared lag cannot be `future`"
        else:
            advice = "declare `%s` with lag %s or later, or leave the annotation off" % (
                name,
                lag_text(value[2]),
            )
        raise CheckProblem(
            at,
            "an annotation cannot lower a lag\n"
            "  `%s` is declared with lag %s, but its value has lag %s%s\n"
            "  hint  : %s"
            % (
                name,
                signed_lag_text(declared[2]),
                signed_lag_text(value[2]),
                cause_text(value[3], hints=False),
                advice,
            ),
        )
    causes = value[3]
    if declared[2] != value[2]:
        line, col = decl["name_span"][0]
        causes = causes + (
            (
                "`%s` at %d:%d is declared with lag %s"
                % (name, line, col, signed_lag_text(declared[2])),
                "the value has lag %s, so declare that or leave the annotation off"
                % lag_text(value[2]),
            ),
        )
    return (declared[0], declared[1], declared[2], causes)


def checked_program(decls, base_dir=None, source_path=None):
    """Each declaration with its checked value, in source order, for a
    program the checker accepts. Raises CheckProblem for one it does not."""
    if any(d["word"] in ("fn", "import") for d in decls):
        from . import expand
        decls = expand.expand_program(decls, base_dir=base_dir, source_path=source_path)
    env = {}  # name -> (value, (line, col) of the defining name)
    checked = []
    for decl in decls:
        name = decl["name"]
        name_at = decl["name_span"][0]
        if name in env:
            first = env[name][1]
            raise CheckProblem(
                name_at, "`%s` is already defined at %d:%d" % (name, first[0], first[1])
            )
        word = decl["word"]
        if word == "input":
            value = from_declared(decl["type_struct"], decl["type_span"][0])
            if value[0] in TIMED and not lag_at_most(value[2], 0):
                hint = "shift `%s` back by %s or more" % (name, lag_text(value[2]))
                if value[1] is not None:
                    hint += ", in whole bars of %s" % parser.duration_text(value[1])
                value = value[:3] + (
                    (
                        (
                            "input `%s` at %d:%d is declared with lag %s"
                            % (name, name_at[0], name_at[1], signed_lag_text(value[2])),
                            hint,
                        ),
                    ),
                )
        else:
            body = decl["body"]
            value = check_expr(env, body)
            if word == "let":
                if decl["type_struct"] is not None:
                    value = check_annotation(name, decl, value)
            else:
                _check_not_bitemporal(body.start, value)
                if value[0] not in SERIES:
                    raise CheckProblem(
                        body.start,
                        "a %s must be a stream or a panel, but this is a %s"
                        % (word, kind_name(value)),
                    )
                if word == "feature" and not lag_at_most(value[2], 0):
                    raise CheckProblem(
                        body.start,
                        "feature reads the future\n"
                        "  feature `%s` has lag %s, and a feature needs a lag of zero or less%s"
                        % (name, signed_lag_text(value[2]), cause_text(value[3], hints=True)),
                    )
        env[name] = (value, name_at)
        checked.append((decl, value))
    return checked


def check_program(decls, base_dir=None, source_path=None):
    """What `htoc --check` prints: one line for each declaration."""
    return "".join(
        "%s %s : %s\n" % (decl["word"], decl["name"], type_text(value))
        for decl, value in checked_program(decls, base_dir=base_dir, source_path=source_path)
    )


def run(path):
    """Return (stdout_text, stderr_text, exit_code), like htoc --check."""
    import os
    with open(path, "rb") as f:
        src = f.read().decode("latin-1")
    try:
        decls = parser.Parser(src).program()
        return check_program(decls, base_dir=os.path.dirname(os.path.abspath(path)), source_path=path), "", 0
    except (lexer.LexError, parser.SyntaxProblem, CheckProblem) as e:
        return "", "%s:%d:%d: error: %s\n" % (path, e.line, e.col, e.message), 1

