"""Train and test splits that cannot leak, worked out from the program.

Every row a program outputs is computed from input rows stamped in a
window around the row's own time t: from t - back to t + ahead. The
checker already knows `ahead` for every name: it is the lag, and a
feature must have it at zero or less. `reach` also works out `back`, the
furthest into the past a row can read, from the same program text.

A label looks ahead by design. With labels that look 5 seconds ahead,
the training row at 09:31:05 is scored on prices up to 09:31:10. If the
test fold starts at 09:31:07, that training row has been fitted to
prices the test fold is scored on. Splitting by time is not enough:
the rows on either side of every boundary overlap.

The rule used here. For a test fold whose rows run from a to b, the
protected stretch is every input row stamped from a to b + ahead: the
test period and everything its labels read. A training row at s reads
input rows from s - back to s + ahead, and is kept only if that misses
the protected stretch:

    s + ahead < a           a row before the fold
    s - back  > b + ahead   a row after the fold

With `back` unbounded (an `asof`, an `ewm`, an expanding `zscore`, a
`present`: anything that can carry an old value forward without
limit), no row after the fold can be kept, and only walk-forward
splits, which train on the past alone, are offered. `reach` says which
line made it unbounded.

scripts/check_purged_cv.py tests the rule the way the compiler's lag
rule is tested: it changes every input row in the protected stretch,
runs the program again, and requires every training row the split kept
to come out identical.
"""

from . import checker, ir, parser

UNBOUNDED = float("inf")


class LeakySplit(Exception):
    """A split that keeps a training row which reads what a test fold is
    scored on, or a split that cannot be made without one."""


class Reach:
    """How far one output name reads from its own timestamp.

    back   nanoseconds into the past, or UNBOUNDED
    ahead  nanoseconds into the future, or UNBOUNDED
    why_back, why_ahead   the step that made each one unbounded, as text,
                          or None while it is finite"""

    def __init__(self, name, word, back, ahead, why_back=None, why_ahead=None):
        self.name = name
        self.word = word
        self.back = back
        self.ahead = ahead
        self.why_back = why_back
        self.why_ahead = why_ahead

    def __repr__(self):
        return "<Reach %s %s: back %s, ahead %s>" % (
            self.word, self.name, _text(self.back), _text(self.ahead))


def _text(ns):
    if ns == UNBOUNDED:
        return "unbounded"
    return parser.duration_text(int(ns))


class _Why:
    """What first made a reach unbounded, named after the first `let`,
    `feature` or `label` it reaches."""

    def __init__(self, what, name=""):
        self.what = what
        self.name = name

    def text(self):
        if self.name:
            return "`%s` uses %s" % (self.name, self.what)
        return "a step uses %s" % self.what


# The reach of one IR node: (back, ahead, why_back, why_ahead), or None
# for a number, which reads no rows at all.
def _combine(reaches):
    reaches = [r for r in reaches if r is not None]
    if not reaches:
        return None
    back = max(r[0] for r in reaches)
    ahead = max(r[1] for r in reaches)
    why_back = next((r[2] for r in reaches if r[0] == back and r[2] is not None), None)
    why_ahead = next((r[3] for r in reaches if r[1] == ahead and r[3] is not None), None)
    return (back, ahead, why_back, why_ahead)


def _unbounded_back(r, what):
    return (UNBOUNDED, r[1], r[2] if r[0] == UNBOUNDED else _Why(what), r[3])


def _unbounded_ahead(r, what):
    return (r[0], UNBOUNDED, r[2], r[3] if r[1] == UNBOUNDED else _Why(what))


def _node_reach(node, got):
    op = node.op
    attrs = dict(node.attrs)
    args = [got[a] for a in node.args]
    if op.startswith("input_"):
        return (0, 0, None, None)
    if op == "const_num":
        return None
    if op in ("neg", "unary_math", "binop", "cmp_op", "clip", "where", "fill", "top"):
        return _combine(args)
    if op == "across":
        return _combine(args)
    if op == "shift":
        r = args[0]
        by = attrs["by_ns"]  # positive reads the past, negative (a lead) the future
        return (r[0] + by, r[1] - by, r[2], r[3])
    if op == "rolling":
        r = args[0]
        width = attrs["width_ns"]
        if attrs["mode"] == "trailing":
            return (r[0] + width, r[1], r[2], r[3])
        half = -(-width // 2) if node.grid is None else node.grid * ((width // 2) // node.grid)
        return (r[0] + half, r[1] + half, r[2], r[3])
    if op == "paired":
        r = _combine(args)
        width = attrs["width_ns"]
        if attrs["mode"] == "trailing":
            return (r[0] + width, r[1], r[2], r[3])
        half = -(-width // 2) if node.grid is None else node.grid * ((width // 2) // node.grid)
        return (r[0] + half, r[1] + half, r[2], r[3])
    if op == "bar":
        r = args[0]
        width = attrs["width_ns"]
        if attrs["stamp"] == "at_end":
            return (r[0] + width, r[1], r[2], r[3])
        return (r[0], r[1] + width, r[2], r[3])
    if op == "asof":
        r = _combine(args)
        r = _unbounded_back(r, "asof, which takes the latest row however old it is")
        if attrs["direction"] == "forward":
            r = _unbounded_ahead(r, "a forward asof, which takes the next row however late it is")
        return r
    if op == "ewm":
        return _unbounded_back(args[0], "ewm, which weighs every earlier row")
    if op in ("zscore", "minmax"):
        what = "%s(..., %s)" % (op, attrs["mode"])
        r = _unbounded_back(args[0], what + ", which reads every earlier row")
        if attrs["mode"] == "full_sample":
            r = _unbounded_ahead(r, what + ", which reads every row of the sample")
        return r
    if op == "present":
        return _unbounded_back(args[0], "present, which counts every stock seen so far")
    if op == "ever":
        r = _unbounded_back(args[0], "ever, which reads the whole sample")
        return _unbounded_ahead(r, "ever, which reads the whole sample")
    if op == "as_of":
        return _unbounded_back(_combine(args), "as_of, which takes the latest revision however old")
    if op == "latest_revision":
        r = _unbounded_back(_combine(args), "latest_revision, which reads every revision")
        return _unbounded_ahead(r, "latest_revision, which reads every revision, later ones too")
    raise NotImplementedError("reach does not know the step `%s`" % op)


def reach_of_checked(source, checked):
    """{name: Reach} for every feature and label of a checked program."""
    prog = ir.lower(source, checked)
    got = {}
    for node in prog.nodes:
        r = _node_reach(node, got)
        if r is not None and node.name:
            for why in (r[2], r[3]):
                if why is not None and not why.name:
                    why.name = node.name
        got[node.id] = r
    out = {}
    for word, pairs in (("feature", prog.features), ("label", prog.labels)):
        for name, nid in pairs:
            r = got[nid]
            if r is None:
                r = (0, 0, None, None)
            out[name] = Reach(
                name, word, r[0], r[1],
                r[2].text() if r[2] is not None else None,
                r[3].text() if r[3] is not None else None,
            )
    return out


def reach(program):
    """{name: Reach} for every feature and label of a compiled Program."""
    return reach_of_checked(program.name, program._checked)


# ---------------------------------------------------------------- splits


def _ns(value, what):
    """A duration given as text ("5s"), a pandas or numpy timedelta, or a
    whole number of nanoseconds."""
    if value is None:
        return None
    if isinstance(value, bool):
        raise TypeError("%s must be a duration, not %r" % (what, value))
    if isinstance(value, int):
        return value
    import pandas as pd
    try:
        return int(pd.Timedelta(value).value)
    except (ValueError, TypeError):
        raise TypeError("%s must be a duration such as '5s', not %r" % (what, value)) from None


def _times(X):
    """The timestamps of the rows of X, as int64 nanoseconds."""
    import numpy as np
    import pandas as pd
    index = getattr(X, "index", X)
    if isinstance(index, pd.MultiIndex):
        level = "time" if "time" in index.names else 0
        index = index.get_level_values(level)
    if isinstance(index, pd.DatetimeIndex):
        return index.asi8 if index.tz is None else index.tz_convert("UTC").asi8
    values = np.asarray(index)
    if np.issubdtype(values.dtype, np.datetime64):
        return values.astype("datetime64[ns]").astype("int64")
    raise TypeError(
        "the rows need timestamps: give a DataFrame or Series indexed by time, or by (time, symbol), "
        "or the timestamps themselves")


def _when(ns):
    import pandas as pd
    return str(pd.Timestamp(int(ns), tz="UTC"))


class PurgedSplit:
    """Cross-validation folds by time, with every training row that reads
    what a test fold is scored on taken out.

        cv = hitherto.PurgedSplit(program, n_splits=5)
        for train, test in cv.split(X): ...
        sklearn.model_selection.cross_val_score(model, X, y, cv=cv)

    With a program, how far its rows read ahead and back comes from
    `reach`: ahead is the most any label or feature looks ahead, back
    the most any of them looks back. Without one, give `horizon` (how far
    the label looks ahead) and, for k-fold, `lookback`.

    scheme "walk_forward" (default): the rows are cut into n_splits + 1
        blocks by time and each block after the first is a test fold,
        trained on the rows before it. `train_window` keeps only that much
        of the past.
    scheme "kfold": the rows are cut into n_splits blocks, each a test
        fold, trained on the rest. Needs a bounded lookback.

    `columns` limits the reach to the features and labels the model uses,
    by name. `lookback` with a program states a lookback the program does
    not prove, for example that an `asof` never carries a price more than
    a minute old. It is then your assumption, not the compiler's.

    X is a DataFrame or Series indexed by time or by (time, symbol), or
    the timestamps themselves. All rows at one time go to the same fold.
    `split` yields positions, as scikit-learn's splitters do."""

    def __init__(self, program=None, n_splits=5, *, scheme="walk_forward", columns=None,
                 horizon=None, lookback=None, train_window=None):
        if scheme not in ("walk_forward", "kfold"):
            raise ValueError("scheme must be 'walk_forward' or 'kfold', not %r" % (scheme,))
        if not isinstance(n_splits, int) or n_splits < 2:
            raise ValueError("n_splits must be a whole number of at least 2")
        self.n_splits = n_splits
        self.scheme = scheme
        self.train_window = _ns(train_window, "train_window")
        given_ahead = _ns(horizon, "horizon")
        given_back = _ns(lookback, "lookback")
        self.assumed = False
        if program is None:
            if given_ahead is None:
                raise ValueError("without a program, give horizon: how far the label looks ahead, such as '5s'")
            self.ahead, self.back = given_ahead, given_back if given_back is not None else UNBOUNDED
            self.why_ahead = None
            self.why_back = None if given_back is not None else "no lookback was given"
            self.assumed = given_back is not None
        else:
            if horizon is not None:
                raise ValueError("horizon comes from the program; give it only without one")
            reaches = reach(program)
            names = list(reaches) if columns is None else list(columns)
            unknown = [n for n in names if n not in reaches]
            if unknown:
                raise ValueError("%s has no feature or label called %s"
                                 % (program.name, ", ".join("`%s`" % n for n in unknown)))
            if not any(reaches[n].word == "label" for n in names):
                raise ValueError("the columns used include no label, and a split needs one to purge for")
            chosen = [reaches[n] for n in names]
            self.ahead = max(max(r.ahead for r in chosen), 0)
            self.why_ahead = next((r.why_ahead for r in chosen if r.ahead == self.ahead and r.why_ahead), None)
            self.back = max(max(r.back for r in chosen), 0)
            self.why_back = next((r.why_back for r in chosen if r.back == self.back and r.why_back), None)
            if given_back is not None:
                if self.back != UNBOUNDED and given_back < self.back:
                    raise ValueError(
                        "lookback %s is shorter than the %s the program reads back, and would let "
                        "training rows read the test fold" % (_text(given_back), _text(self.back)))
                if self.back == UNBOUNDED:
                    self.back, self.assumed = given_back, True
        if self.ahead == UNBOUNDED:
            raise LeakySplit(
                "a label or feature reads without limit into the future (%s), so no training row "
                "can be kept on either side of a test fold" % (self.why_ahead or "unbounded"))
        if scheme == "kfold" and self.back == UNBOUNDED:
            raise LeakySplit(
                "k-fold trains on rows after the test fold, and those rows must not read back into it, "
                "but %s, so they can. Use scheme='walk_forward', which trains on the past alone, or "
                "give lookback= if you know how old a carried value can be, as your own assumption."
                % (self.why_back or "the lookback is unbounded"))

    def __repr__(self):
        return "PurgedSplit(n_splits=%d, scheme=%r, ahead=%s, back=%s%s)" % (
            self.n_splits, self.scheme, _text(self.ahead), _text(self.back),
            ", assumed" if self.assumed else "")

    def get_n_splits(self, X=None, y=None, groups=None):
        return self.n_splits

    def _blocks(self, times):
        import numpy as np
        unique = np.unique(times)
        count = self.n_splits + 1 if self.scheme == "walk_forward" else self.n_splits
        if len(unique) < count:
            raise ValueError("%d distinct times cannot make %d blocks" % (len(unique), count))
        return [(int(block[0]), int(block[-1])) for block in np.array_split(unique, count)]

    def _keep(self, times, a, b):
        """Training rows for a test fold from a to b."""
        before = times + self.ahead < a
        if self.train_window is not None:
            before &= times >= a - self.train_window
        if self.scheme == "walk_forward":
            return before
        return before | (times - self.back > b + self.ahead)

    def split(self, X, y=None, groups=None):
        import numpy as np
        times = _times(X)
        blocks = self._blocks(times)
        tests = blocks[1:] if self.scheme == "walk_forward" else blocks
        for a, b in tests:
            test = np.flatnonzero((times >= a) & (times <= b))
            train = np.flatnonzero(self._keep(times, a, b))
            if len(train) == 0:
                raise LeakySplit(
                    "the test fold from %s to %s leaves no training rows: every earlier row reads into it. "
                    "Use fewer folds or more data." % (_when(a), _when(b)))
            yield train, test

    def check(self, X, train, test):
        """Raise LeakySplit if any training row reads an input row that the
        test rows' labels read: the stretch from each test row's time to
        that time plus the horizon. Works on any split, so a split made by
        hand, by TimeSeriesSplit or by KFold(shuffle=True) can be checked
        against this program."""
        import numpy as np
        times = _times(X)
        train = np.asarray(train)
        test = np.asarray(test)
        both = np.intersect1d(train, test)
        if len(both):
            raise LeakySplit("%d rows are in both the training and the test set" % len(both))
        if len(test) == 0 or len(train) == 0:
            return
        # The stretches each test label reads, merged where they touch.
        starts = np.sort(times[test])
        ends = starts + self.ahead
        merged_start, merged_end = [int(starts[0])], [int(ends[0])]
        for s, e in zip(starts[1:], ends[1:]):
            if s <= merged_end[-1]:
                merged_end[-1] = max(merged_end[-1], int(e))
            else:
                merged_start.append(int(s))
                merged_end.append(int(e))
        merged_start = np.array(merged_start, dtype="int64")
        merged_end = np.array(merged_end, dtype="int64")
        s = times[train]
        lo = s - self.back if self.back != UNBOUNDED else np.full(len(s), np.iinfo("int64").min)
        hi = s + self.ahead
        # The first stretch that ends at or after the start of each row's reach.
        k = np.searchsorted(merged_end, lo, side="left")
        hit = k < len(merged_end)
        hit[hit] = merged_start[k[hit]] <= hi[hit]
        bad = np.flatnonzero(hit)
        if len(bad):
            first = bad[0]
            raise LeakySplit(
                "%d of %d training rows read input rows that the test labels read. The first: the "
                "training row at %s reads from %s to %s, and a test label reads from %s to %s. "
                "With labels %s ahead, drop training rows within that much of the test fold on "
                "either side (and, after it, the lookback too), or use hitherto.PurgedSplit."
                % (len(bad), len(train), _when(s[first]),
                   "the start" if self.back == UNBOUNDED else _when(lo[first]), _when(hi[first]),
                   _when(merged_start[k[first]]), _when(merged_end[k[first]]), _text(self.ahead)))


def frame(result, dropna=True):
    """One table from what `Program.run` returns: a row for each time, or
    each (time, symbol) when any output is a panel, and a column for each
    feature and label. A stream beside panels is repeated for every symbol
    at its time. With dropna, rows missing any value are left out."""
    import pandas as pd
    columns = {}
    for group in ("features", "labels"):
        for name, value in result[group].items():
            columns[name] = value
    panels = {n: v for n, v in columns.items() if isinstance(v, dict)}
    if not panels:
        out = pd.DataFrame(columns)
        out.index.name = "time"
    else:
        parts = {}
        for name, panel in panels.items():
            pieces = [s.rename(name).to_frame().assign(symbol=sym) for sym, s in panel.items() if len(s)]
            part = pd.concat(pieces) if pieces else pd.DataFrame({name: [], "symbol": []})
            part.index.name = "time"
            parts[name] = part.set_index("symbol", append=True)[name]
        out = pd.concat(parts, axis=1)
        for name, value in columns.items():
            if name not in panels:
                out[name] = value.reindex(out.index.get_level_values("time")).to_numpy()
        out = out[list(columns)].sort_index()
    if dropna:
        out = out.dropna()
    return out
