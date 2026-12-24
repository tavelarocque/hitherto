"""Does this Python function read the future? Run it and see.

    import hitherto

    report = hitherto.audit(build_features, prices)
    print(report.text())
    report.raise_if_leaky()

`build_features` is any function that takes a table and gives one back:
pandas, numpy, a library, a model. `audit` never reads its source. It
runs it on `prices`, picks a moment T, changes what comes after T, and
runs it again. A row stamped T or earlier must come out the same, since
nothing it was allowed to know has changed. If it does not, the function
read the future.

What comes after T is changed in three ways, because each finds leaks the
others cannot:

    values   the later rows get other values, some much larger and some
             much smaller than any before
    end      the later rows are not there at all, as on the day T itself
             (not tried for the few moments at the very start, where a
             function would be left with less data than it needs)
    gaps     half of the later rows are missing, and half of the symbols
             never trade again

This is a test and not a proof. It says "no leak found", for the columns,
moments and changes it tried, and it lists the columns it could not test.
A program in the Hitherto language is checked by its types instead, before
it runs.
"""

import copy
import importlib
import importlib.util
import os
import sys
import warnings
from types import SimpleNamespace



class _Later:
    """A module that is imported when it is first used, so that `import
    hitherto` and compiling a program still need neither."""

    def __init__(self, name):
        self._name = name

    def __getattr__(self, attribute):
        return getattr(importlib.import_module(self._name), attribute)


np, pd = _Later("numpy"), _Later("pandas")

USAGE = """usage: hitherto --audit <file.py>:<function> <data.csv> [--time COLUMN] [--symbol COLUMN] [--label COLUMN]...
"""
CHANGES = ("values", "end", "gaps")
EARLY = (5, 15, 40)  # a leak in a warm-up only shows at an early cut
ROWS = "<rows>"
TINY = 1e-12


class ReadsTheFuture(Exception):
    """Raised by raise_if_leaky(). Its text is the report."""


class Leak:
    """A column whose value at some row changed with what came after it.

    column     its name, or "<rows>" when rows themselves came and went
    ahead      the most steps of time past its own stamp that a row was
               seen to depend on. It reads at least this far.
    reach      "fixed": the same distance wherever it was tried
               "whole": as far as there is data, so any row can change
               "start": only rows near the start of the table change
    changes    which of "values", "end" and "gaps" showed it
    rows       how many rows changed, at the cut where most did
    known      how many rows were compared at that cut
    example    (cut, stamp, value before, value after)
    """

    def __init__(self, column, ahead, reach, changes, rows, known, example, last=None):
        self.column = column
        self.ahead = ahead
        self.reach = reach
        self.changes = changes
        self.rows = rows
        self.known = known
        self.example = example
        self.last = last


class FutureReport:
    """The result of audit().

    ok         True when something was tested, no leak was found and every
               output could be repeated. It is not a proof.
    leaks      [Leak], worst first
    clean      columns that were tested and did not change
    untested   {column: why nothing can be said about it}
    unstable   columns that differ between two runs on the same data
    labels     the columns that were said to be labels, not tested
    notes      other things worth knowing
    failed     [(cut, change, error)] for runs that stopped with an error
    cuts       the moments tried
    runs       how many times the function was run
    compared   how many values were compared
    """

    def __init__(self, leaks, clean, untested, unstable, labels, notes, failed, cuts, runs, compared):
        self.leaks = leaks
        self.clean = clean
        self.untested = untested
        self.unstable = unstable
        self.labels = labels
        self.notes = notes
        self.failed = failed
        self.cuts = cuts
        self.runs = runs
        self.compared = compared

    @property
    def ok(self):
        return bool(self.clean) and not self.leaks and not self.unstable

    def text(self):
        lines = []
        for leak in self.leaks:
            if leak.column == ROWS:
                lines.append("which rows come out depends on the future")
            else:
                lines.append("%s reads the future" % leak.column)
            cut, stamp, before, after = leak.example
            lines.append("  found   : with the data after %s changed, %s" % (_stamp(cut), (
                "the row at %s %s" % (_stamp(stamp), "is gone" if after is None else "appears")
                if leak.column == ROWS else
                "its value at %s went from %s to %s" % (_stamp(stamp), _value(before), _value(after)))))
            lines.append("  reach   : %s" % {
                "fixed": "at least %d step%s of time ahead" % (leak.ahead, "" if leak.ahead == 1 else "s"),
                "whole": "the rest of the table: %d of %d earlier rows changed" % (leak.rows, leak.known),
                "start": "only at the start of the table: no row after %s changed" % _stamp(leak.last),
            }[leak.reach])
            if "values" not in leak.changes:
                lines.append("  cause   : not the later values but which later rows there are (seen by: %s)"
                             % ", ".join(leak.changes))
            if leak.reach == "fixed" and leak.column != ROWS:
                lines.append("  hint    : if this is the target and not a feature, pass labels=[%r]" % leak.column)
        for name in self.unstable:
            lines.append("%s differs between two runs on the same data, so it cannot be tested" % name)
            lines.append("  hint    : fix the random seed inside the function")
        if not lines:
            lines.append("no leak found" if self.clean else "nothing could be tested")
        lines.append("tested %d column%s at %d moments, %d runs, %d values compared"
                     % (len(self.clean) + len([k for k in self.leaks if k.column != ROWS]),
                        "" if len(self.clean) + len([k for k in self.leaks if k.column != ROWS]) == 1 else "s",
                        len(self.cuts), self.runs, self.compared))
        for name, why in self.untested.items():
            lines.append("not tested: %s (%s)" % (name, why))
        if self.labels:
            lines.append("labels, not tested: %s" % ", ".join(self.labels))
        lines += ["note: %s" % n for n in self.notes]
        if self.failed:
            cut, change, error = self.failed[0]
            lines.append("note: %d of %d runs stopped with an error and tested nothing; the first, with %s changed after %s: %s"
                         % (len(self.failed), self.runs, change, _stamp(cut), error))
        return "\n".join(lines) + "\n"

    def raise_if_leaky(self):
        if not self.ok:
            raise ReadsTheFuture(self.text())
        return self


def _stamp(t):
    if isinstance(t, (pd.Timestamp, np.datetime64)):
        t = pd.Timestamp(t)
        return str(t.date()) if t == t.normalize() and t.tzinfo is None else str(t)
    return "row %s" % (t,)


def _value(v):
    if v is None or (isinstance(v, float) and np.isnan(v)):
        return "missing"
    return "%.6g" % v if isinstance(v, (float, np.floating)) else str(v)


# --- the data that goes in ---

class _Table:
    """One input table: the pandas object and the stamp of each row."""

    def __init__(self, obj, time, symbol, name):
        self.obj = obj
        self.name = name
        is_frame = isinstance(obj, pd.DataFrame)
        self.time = time if is_frame and time is not None and time is not False and time in obj.columns else None
        self.symbol = symbol if is_frame and symbol is not None and symbol in obj.columns else None
        self.symbol_level = None
        self.level = None
        if self.time is not None:
            pass
        elif isinstance(obj.index, pd.MultiIndex):
            self.level = _time_level(obj.index, time, name)
            if self.symbol is None and symbol is not None and symbol in obj.index.names:
                self.symbol_level = symbol
        else:
            if is_frame and time not in (None, False) and time != obj.index.name:
                raise ValueError("%s has no column or index named %r" % (name, time))
            if is_frame and time is None and not isinstance(obj.index, pd.DatetimeIndex):
                dates = [c for c in obj.columns if pd.api.types.is_datetime64_any_dtype(obj[c])]
                if dates:
                    raise ValueError("%s has a plain index and a column of dates: pass time=%r to use it, "
                                     "or time=False if the rows are in order of time" % (name, dates[0]))
        if is_frame and symbol is not None and self.symbol is None and self.symbol_level is None:
            raise ValueError("%s has no column or index level named %r" % (name, symbol))
        self.stamps = self.stamps_of(obj)

    def stamps_of(self, obj):
        if self.time is not None:
            return _as_stamps(obj[self.time], self.name)
        return _as_stamps(obj.index if self.level is None else obj.index.get_level_values(self.level), self.name)

    def view(self, obj):
        """A changed copy of the table, with its stamps."""
        return SimpleNamespace(obj=obj, stamps=self.stamps_of(obj))

    def symbols(self):
        if self.symbol is not None:
            return self.obj[self.symbol].to_numpy()
        if self.symbol_level is not None:
            return self.obj.index.get_level_values(self.symbol_level).to_numpy()
        return None


def _time_level(index, time, name):
    if time not in (None, False):
        if time not in index.names:
            raise ValueError("%s has no column or index level named %r" % (name, time))
        return index.names.index(time)
    levels = [i for i in range(index.nlevels) if pd.api.types.is_datetime64_any_dtype(index.levels[i])]
    if len(levels) != 1:
        raise ValueError("%s has an index of several levels: say which one is the time with time=" % name)
    return levels[0]


def _as_stamps(values, name):
    """The stamps as something that sorts: a DatetimeIndex or a numeric index."""
    index = pd.Index(values)
    if isinstance(index, pd.PeriodIndex):
        index = index.to_timestamp()
    if not (isinstance(index, pd.DatetimeIndex) or pd.api.types.is_numeric_dtype(index)):
        try:
            index = pd.DatetimeIndex(pd.to_datetime(index))
        except (ValueError, TypeError) as e:
            raise ValueError("the times of %s are neither dates nor numbers: %s" % (name, e)) from None
    if index.hasnans:
        raise ValueError("%s has rows with no time" % name)
    return index


def _leaves(data, path="data"):
    """Every pandas object in `data`, which may sit in dicts, lists and tuples."""
    if isinstance(data, (pd.Series, pd.DataFrame)):
        yield path, data
    elif isinstance(data, dict):
        for k, v in data.items():
            yield from _leaves(v, "%s[%r]" % (path, k))
    elif isinstance(data, (list, tuple)):
        for i, v in enumerate(data):
            yield from _leaves(v, "%s[%d]" % (path, i))


def _rebuild(data, new, path="data"):
    if isinstance(data, (pd.Series, pd.DataFrame)):
        return new[path].copy(deep=True)
    if isinstance(data, dict):
        return {k: _rebuild(v, new, "%s[%r]" % (path, k)) for k, v in data.items()}
    if isinstance(data, tuple) and hasattr(data, "_fields"):
        return type(data)(*(_rebuild(v, new, "%s[%d]" % (path, i)) for i, v in enumerate(data)))
    if isinstance(data, (list, tuple)):
        return type(data)(_rebuild(v, new, "%s[%d]" % (path, i)) for i, v in enumerate(data))
    return copy.deepcopy(data)


def _other_values(rng, table, later, size):
    """The table with other values in its later rows. A later row takes
    the values of a row drawn from the table, from the same symbol, and its
    numbers are then multiplied by one factor for the whole row. So a high
    stays above a low, a missing value stays possible, and `size` makes
    the new values larger or smaller than all before."""
    obj = table.obj.copy(deep=True)
    where = np.flatnonzero(later)
    if not len(where):
        return obj
    symbols = table.symbols()
    take = rng.integers(0, len(obj), len(where))
    if symbols is not None:
        codes = pd.factorize(symbols)[0]
        order = np.argsort(codes, kind="stable")
        counts = np.bincount(codes[codes >= 0], minlength=codes.max() + 1)
        starts = np.searchsorted(codes[order], np.arange(codes.max() + 1))
        mine = codes[where]
        some = mine >= 0
        take[some] = order[starts[mine[some]] + (rng.random(some.sum()) * counts[mine[some]]).astype(int)]
    factor = size * np.exp(rng.normal(0, 0.3, len(where)))
    columns = [obj] if isinstance(obj, pd.Series) else [obj.iloc[:, i] for i in range(obj.shape[1])]
    names = [None] if isinstance(obj, pd.Series) else list(obj.columns)
    done = []
    for name, col in zip(names, columns):
        kept = name is not None and name in (table.time, table.symbol)
        if kept or pd.api.types.is_datetime64_any_dtype(col) or isinstance(col.dtype, pd.PeriodDtype):
            done.append(col)
            continue
        new = col.iloc[take]
        if pd.api.types.is_float_dtype(col):
            new = new * factor
        elif pd.api.types.is_integer_dtype(col) and col.nunique() > 10:
            new = (new.astype("float64") * factor).round()
            if isinstance(col.dtype, np.dtype):
                limits = np.iinfo(col.dtype)
                new = new.clip(float(limits.min) / 2, float(limits.max) / 2)
        new = new.astype(col.dtype)
        spots = np.arange(len(col))
        spots[where] = len(col) + np.arange(len(where))
        joined = pd.concat([col, new]).iloc[spots]
        joined.index = col.index
        done.append(joined)
    if isinstance(obj, pd.Series):
        return done[0]
    out = pd.concat(done, axis=1)
    out.columns = obj.columns
    return out


def _with_gaps(rng, tables, cut):
    """Half of the later rows missing, and half of the symbols gone."""
    names = sorted({s for t in tables.values() if t.symbols() is not None for s in pd.unique(t.symbols()) if not pd.isna(s)}, key=str)
    gone = {s for s in names if rng.random() < 0.5}
    out = {}
    for path, t in tables.items():
        keep = (t.stamps <= cut) | (rng.random(len(t.obj)) < 0.5)
        if gone and t.symbols() is not None:
            keep &= (t.stamps <= cut) | ~pd.Series(t.symbols()).isin(gone).to_numpy()
        out[path] = t.obj[np.asarray(keep)]
    return out


# --- what comes out ---

def _columns(result, tables, time, symbol):
    """{column: (values, the stamp of each row, {what a row is called: its
    position})}."""
    out = {}

    def add(prefix, obj):
        if isinstance(obj, dict):
            for k, v in obj.items():
                add("%s%s." % (prefix, k), v)
            return
        if isinstance(obj, (list, tuple)):
            for i, v in enumerate(obj):
                add("%s%d." % (prefix, i), v)
            return
        if isinstance(obj, np.ndarray) and obj.ndim in (1, 2):
            first = next(iter(tables.values()))
            if len(obj) != len(first.obj):
                raise TypeError("the function gave an array of %d rows for a table of %d, so its rows have no times. "
                                "Give back a Series or DataFrame" % (len(obj), len(first.obj)))
            obj = pd.DataFrame(obj, index=first.obj.index) if obj.ndim == 2 else pd.Series(obj, index=first.obj.index)
        if isinstance(obj, pd.Series):
            name = prefix[:-1] if prefix else str(obj.name if obj.name is not None else "output")
            stamps, key = _rows_of(obj.to_frame(), tables, None, None)
            out[name] = (obj, stamps, key)
            return
        if not isinstance(obj, pd.DataFrame):
            raise TypeError("the function gave back %s. It has to give a Series, a DataFrame, an array with a row for "
                            "each row of the table, or a dict of those" % type(obj).__name__)
        stamps, key = _rows_of(obj, tables, time, symbol)
        used = {}
        for i, c in enumerate(obj.columns):
            if c is not None and c == time:
                continue
            label = "/".join(map(str, c)) if isinstance(c, tuple) else str(c)
            used[label] = used.get(label, 0) + 1
            if used[label] > 1:
                label = "%s#%d" % (label, used[label])
            out[prefix + label] = (obj.iloc[:, i], stamps, key)

    add("", result)
    if not out:
        raise TypeError("the function gave back nothing to test")
    return out


def _rows_of(frame, tables, time, symbol):
    """The stamps of an output's rows, and {what a row is called: its position}."""
    index = frame.index
    if time not in (None, False) and time in frame.columns:
        stamps = _as_stamps(frame[time], "the output")
        parts = [stamps]
        if symbol is not None and symbol in frame.columns:
            parts.append(pd.Index(frame[symbol]))
        elif isinstance(index, pd.MultiIndex):
            parts.append(index)
    else:
        stamps = None
        dated = any(isinstance(t.stamps, pd.DatetimeIndex) for t in tables.values())
        parts = [index]
        if isinstance(index, pd.MultiIndex):
            for i in range(index.nlevels):
                level = index.get_level_values(i)
                stamps = _look_up(level, tables, dated)
                if stamps is not None:
                    break
        else:
            stamps = _look_up(index, tables, dated)
        if stamps is None:
            raise TypeError("the rows the function gave back cannot be put in time: their index is neither the "
                            "table's own index nor times%s" % ("" if time in (None, False) else ", and there is no column %r" % time))
        if symbol is not None and symbol in frame.columns:
            parts.append(pd.Index(frame[symbol]))
    key = pd.Series(list(zip(*parts)) if len(parts) > 1 else list(parts[0]), dtype=object)
    if key.duplicated().any():
        key = pd.Series(list(zip(key, key.groupby(key, sort=False).cumcount())), dtype=object)
    return stamps, {k: i for i, k in enumerate(key)}


def _look_up(index, tables, dated):
    """The stamps of these row labels, or None if they are not rows of any table."""
    if isinstance(index, pd.PeriodIndex):
        index = index.to_timestamp()
    if isinstance(index, pd.DatetimeIndex):
        return index if dated else None
    for t in tables.values():
        own = t.obj.index
        if isinstance(own, (pd.MultiIndex, pd.DatetimeIndex)) or not own.is_unique:
            continue
        at = own.get_indexer(index)
        if len(at) and (at >= 0).all():
            return t.stamps[at]
        if not len(at):
            return t.stamps[:0]
    return None


def _differ(a, b, tolerance):
    """Which of two aligned columns' rows differ."""
    if _numeric(a) and _numeric(b):
        x, y = a.to_numpy("float64", na_value=np.nan), b.to_numpy("float64", na_value=np.nan)
        none_x, none_y = np.isnan(x), np.isnan(y)
        with np.errstate(all="ignore"):
            size = np.abs(np.where(np.isfinite(x), x, 0.0))
            usual = float(np.median(size[size > 0])) if (size > 0).any() else 0.0
            room = tolerance * np.maximum(np.maximum(size, np.abs(np.where(np.isfinite(y), y, 0.0))), usual) + TINY
            apart = (x != y) & ~(np.abs(x - y) <= room)
        return (none_x != none_y) | (~none_x & ~none_y & apart)
    x, y = a.astype(object).to_numpy(), b.astype(object).to_numpy()
    none_x, none_y = pd.isna(a).to_numpy(), pd.isna(b).to_numpy()
    same = np.array([bool(np.all(p == q)) for p, q in zip(x, y)], dtype=bool)
    return (none_x != none_y) | (~none_x & ~none_y & ~same)


def _numeric(s):
    return pd.api.types.is_numeric_dtype(s.dtype) and not pd.api.types.is_complex_dtype(s.dtype)


def _plain(v):
    if pd.isna(v) if np.ndim(v) == 0 else False:
        return None
    return v.item() if isinstance(v, np.generic) else v


class _Seen:
    """What was seen of one output column over all runs."""

    def __init__(self):
        self.moves = []    # (cut position, change, rows moved, rows known, ahead, first stamp, last stamp, example)
        self.reacted = False
        self.had_value = False
        self.older = True  # rows only ever appeared, and before the first row there was
        self.known = {}    # cut position: rows compared


def _match(a, b, cut):
    """Pair the rows of two outputs. Gives, as positions, the pairs known
    by the cut and the pairs after it, and the known rows of each that the
    other lacks, and whether the rows after the cut are the same ones."""
    old_known, new_known = np.asarray(a[1] <= cut), np.asarray(b[1] <= cut)
    at = np.array([b[2].get(k, -1) for k in a[2]], dtype=int)
    paired = at >= 0
    here = np.flatnonzero(paired & old_known)
    after = np.flatnonzero(paired & ~old_known)
    taken = np.zeros(len(b[2]), dtype=bool)
    taken[at[paired]] = True
    same_after = len(after) == int((~old_known).sum()) == int((~new_known).sum())
    return (here, at[here]), (after, at[after]), np.flatnonzero(~paired & old_known), np.flatnonzero(~taken & new_known), same_after


def _compare(first, second, cut, at, steps, change, seen, tolerance, other):
    """Compare two outputs up to the cut. Returns how many values were compared."""
    if change == "end" and not set(first) & set(second):
        # With too little data some functions give something else back, and that is no leak.
        other.append(cut)
        return 0
    compared = 0
    matched, rows = {}, {}
    rows_older = True

    def behind(stamp):
        return at - int(steps.searchsorted(stamp)) + 1

    for name in list(first) + [n for n in second if n not in first]:
        a, b = first.get(name), second.get(name)
        side = seen.setdefault(name, _Seen())
        # A column that only one run has is missing in every row of the other.
        a = a or (pd.Series(np.nan, index=b[0].index), b[1], b[2])
        b = b or (pd.Series(np.nan, index=a[0].index), a[1], a[2])
        pair = (id(a[2]), id(b[2]))
        if pair not in matched:
            matched[pair] = _match(a, b, cut)
            lost, new = matched[pair][2:4]
            if len(lost):
                rows[pair, True] = (a[1][lost], True, int((a[1] <= cut).sum()))
                rows_older = False
            if len(new):
                rows[pair, False] = (b[1][new], False, int((a[1] <= cut).sum()))
                rows_older = rows_older and b[1][new].max() < a[1].min()
        (p_at, q_at), (p_after, q_after), _, _, same_after = matched[pair]
        p, q = a[0].iloc[p_at], b[0].iloc[q_at]
        side.had_value |= bool(p.notna().any())
        side.known[at] = len(p)
        compared += len(p)
        moved = np.flatnonzero(_differ(p, q, tolerance))
        if len(moved):
            times = a[1][p_at[moved]]
            i = int(moved[0])
            side.moves.append((at, change, len(moved), len(p), behind(times.min()), times.min(), times.max(),
                               (cut, times[0], _plain(p.iloc[i]), _plain(q.iloc[i]))))
        if not side.reacted:  # rows missing from the output prove nothing when they are missing from the input
            side.reacted = (change == "values" and not same_after) or bool(_differ(a[0].iloc[p_after], b[0].iloc[q_after], tolerance).any())
    side = seen.setdefault(ROWS, _Seen())
    side.older &= rows_older
    for times, gone, known in rows.values():
        side.moves.append((at, change, len(times), known, behind(times.min()), times.min(), times.max(),
                           (cut, times.min(), "there" if gone else None, None if gone else "there")))
    return compared


def _leak(name, side, changes_run):
    """Sum up the moves of one column."""
    worst = max(side.moves, key=lambda m: (m[2], m[0]))
    ahead = max(m[4] for m in side.moves)
    late = max(m[0] for m in side.moves)
    last = max(m[6] for m in side.moves)
    clean_after = [at for at, known in side.known.items() if at > late and known]
    by_cut = {}
    for m in side.moves:
        by_cut[m[0]] = max(by_cut.get(m[0], 0), m[4])
    if len(clean_after) >= 2 and late <= max(EARLY):
        reach = "start"
    elif _grows(by_cut):
        reach = "whole"
    else:
        reach = "fixed"
    return Leak(name, ahead, reach, [c for c in changes_run if any(m[1] == c for m in side.moves)],
                worst[2], worst[3], worst[7], last)


def _grows(by_cut):
    """Whether the distance read grows with the data behind the cut, as it
    does when every row reads the whole table. A lead reads as far at a
    late cut as at an early one."""
    late = sorted(by_cut)[-2:]
    return len(late) == 2 and by_cut[late[1]] > by_cut[late[0]] and all(2 * by_cut[at] > at + 1 for at in late)


def audit(fn, data, time=None, symbol=None, labels=(), cuts=12, seed=0, tolerance=1e-9):
    """Run `fn` on `data` and on copies of it whose future is different, and
    report every output column whose earlier rows change.

    fn         a function of one argument that gives back a Series, a
               DataFrame, an array with a row for each row of the table, or
               a dict of those
    data       a Series or DataFrame, or a dict, list or tuple of them. A
               row is taken as known at its time, and not before
    time       the column or index level that holds the time. Left out: the
               index. False: the rows are in order of time and the index
               says nothing
    symbol     the column or index level that tells stocks apart, for a
               table with many stocks. Half of them stop trading in "gaps"
    labels     output columns that are meant to look ahead
    cuts       how many moments to try, spread over the data, besides three
               near its start. Or a list of moments
    tolerance  how far apart two numbers may be, relative to their size

    `fn` gets a copy each time, so it may change its argument. It has to
    give the same answer twice on the same data. Returns a FutureReport."""
    labels = [labels] if isinstance(labels, str) else [str(x) for x in labels]
    tables = {path: _Table(obj, time, symbol, path) for path, obj in _leaves(data)}
    if not tables:
        raise TypeError("data has to be a Series or DataFrame, or a dict, list or tuple of them")
    if len({isinstance(t.stamps, pd.DatetimeIndex) for t in tables.values()}) > 1:
        raise ValueError("some tables have dates and others plain numbers for their times")
    steps = pd.Index([])
    for t in tables.values():
        steps = t.stamps.unique() if not len(steps) else steps.union(t.stamps.unique())
    steps = steps.sort_values()
    if len(steps) < 3:
        raise ValueError("the data has %d moments, and a test needs at least 3" % len(steps))
    rng = np.random.default_rng(seed)
    moments = _moments(rng, steps, cuts)

    def run(new):
        return _columns(fn(_rebuild(data, new)), {p: tables[p].view(new[p]) for p in tables}, time, symbol)

    same = {p: t.obj for p, t in tables.items()}
    first = run(same)
    again = {}
    _compare(first, run(same), steps[-1], len(steps) - 1, steps, "again", again, tolerance, [])
    unstable = sorted(n for n, s in again.items() if s.moves and n != ROWS)
    if again[ROWS].moves:
        raise ValueError("the function gives back different rows when it is run twice on the same data, so it cannot be tested")
    unknown = [x for x in labels if x not in first]
    if unknown:
        raise ValueError("labels names %s, which the function does not give back. It gives: %s" % (", ".join(unknown), ", ".join(first)))

    seen, other, failed, runs, compared = {}, [], [], 2, 0
    for at in moments:
        cut = steps[at]
        early = at in EARLY and len(moments) > len(EARLY)
        later = {p: np.asarray(t.stamps > cut) for p, t in tables.items()}
        for change, make in (
                ("values", lambda: {p: _other_values(rng, t, later[p], 3.0) for p, t in tables.items()}),
                ("values", lambda: {p: _other_values(rng, t, later[p], 1 / 3.0) for p, t in tables.items()}),
                ("end", lambda: {p: t.obj[~later[p]] for p, t in tables.items()}),
                ("gaps", lambda: _with_gaps(rng, tables, cut))):
            if change == "end" and early:
                continue  # a handful of rows is less than most windows need
            runs += 1
            try:
                with warnings.catch_warnings():
                    warnings.simplefilter("ignore")
                    second = run(make())
            except Exception as e:  # noqa: BLE001  (whatever the caller's function raises)
                failed.append((cut, change, "%s: %s" % (type(e).__name__, str(e)[:160])))
                continue
            compared += _compare(first, second, cut, at, steps, change, seen, tolerance, other)
    if len(failed) == runs - 2:
        raise RuntimeError("the function runs on the data as it is and on none of the changed copies, so nothing was tested. "
                           "The first error: %s" % failed[0][2])

    leaks, clean, untested, notes = [], [], {}, []
    rows = seen.pop(ROWS)
    for name, side in seen.items():
        if name in labels or name in unstable:
            continue
        if side.moves:
            leaks.append(_leak(name, side, CHANGES))
        elif not side.had_value:
            untested[name] = "it had no value before any of the moments tried"
        elif not side.reacted:
            untested[name] = "it did not react to any change of the data, not even after the change"
        else:
            clean.append(name)
    if rows.moves:
        if rows.older:
            notes.append("the function gives back only its latest rows, so few or none of them could be compared")
        elif labels:
            notes.append("which rows come out depends on later data. That is as it should be if the rows with no label "
                         "yet are dropped")
        else:
            rows.known = dict(next(iter(seen.values())).known)
            leaks.append(_leak(ROWS, rows, CHANGES))
    if other:
        notes.append("with only the data up to %s the function gives other columns back, so \"end\" could not be compared there"
                     % _stamp(max(other)))
    leaks.sort(key=lambda k: (k.column == ROWS, -k.ahead, k.column))
    return FutureReport(leaks, clean, untested, unstable, labels, notes, failed, [steps[i] for i in moments], runs, compared)


def _moments(rng, steps, cuts):
    """Positions in `steps` to cut after."""
    last = len(steps) - 2
    if isinstance(cuts, (int, np.integer)) and not isinstance(cuts, bool):
        if cuts < 1:
            raise ValueError("cuts has to be at least 1")
        edges = np.linspace(0.1, 1.0, int(cuts) + 1) * last
        picks = [int(rng.integers(int(a), max(int(b), int(a) + 1))) for a, b in zip(edges[:-1], edges[1:])]
        picks += [e for e in EARLY if e < last]
    else:
        picks = []
        for c in cuts:
            c = pd.Timestamp(c) if isinstance(steps, pd.DatetimeIndex) else c
            if isinstance(steps, pd.DatetimeIndex) and c.tzinfo is None and steps.tz is not None:
                c = c.tz_localize(steps.tz)
            at = int(steps.searchsorted(c, side="right")) - 1
            if not 0 <= at <= last:
                raise ValueError("the cut %s leaves no data on one side of it" % (c,))
            picks.append(at)
    return sorted({min(max(p, 0), last) for p in picks})


def command(arguments):
    """`hitherto --audit`. Returns (output, error, exit code): 0 if no leak
    was found, 1 if one was or nothing could be tested, 2 if the command
    makes no sense."""
    options = {"--time": None, "--symbol": None, "--label": []}
    places = []
    i = 0
    while i < len(arguments):
        word, equals, value = arguments[i].partition("=")
        if word in options:
            if not equals:
                i += 1
                if i == len(arguments):
                    return "", USAGE, 2
                value = arguments[i]
            if word == "--label":
                options[word].append(value)
            else:
                options[word] = value
        elif arguments[i].startswith("-"):
            return "", USAGE, 2
        else:
            places.append(arguments[i])
        i += 1
    if len(places) != 2 or ":" not in places[0]:
        return "", USAGE, 2
    path, name = places[0].rsplit(":", 1)
    for p in (path, places[1]):
        if not os.path.exists(p):
            return "", "hitherto: no such file: %s\n" % p, 2
    folder = os.path.dirname(os.path.abspath(path))
    if folder not in sys.path:
        sys.path.insert(0, folder)
    spec = importlib.util.spec_from_file_location(os.path.splitext(os.path.basename(path))[0], path)
    if spec is None:
        return "", "hitherto: %s is not a Python file\n" % path, 2
    module = importlib.util.module_from_spec(spec)
    sys.modules.setdefault(spec.name, module)
    spec.loader.exec_module(module)
    fn = getattr(module, name, None)
    if not callable(fn):
        return "", "hitherto: %s has no function %s\n" % (path, name), 2
    try:
        table = pd.read_parquet(places[1]) if places[1].endswith((".parquet", ".pq")) else pd.read_csv(places[1])
        time = options["--time"]
        if time is not None and time in table.columns:
            table[time] = pd.to_datetime(table[time])
            if options["--symbol"] is None:
                table = table.set_index(time)
        report = audit(fn, table, time=time, symbol=options["--symbol"], labels=options["--label"])
    except (ValueError, TypeError, RuntimeError) as e:
        return "", "hitherto: %s\n" % e, 2
    return report.text(), "", 0 if report.ok else 1
