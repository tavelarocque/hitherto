#!/usr/bin/env python3
"""hitherto.audit against answers that do not come from it.

1. Functions written by hand, each with a known leak or none, and what the
   report has to say of it: which column, how far ahead, which change.
2. Random Hitherto programs, compiled to pandas. The checker knows the lag
   of every output. An output whose lag is zero or less reads nothing past
   its stamp, so audit may never flag it. An output whose lag is above zero
   may, and audit has to find most of those that do.
3. What it must refuse or say it cannot test.

    python3 scripts/check_audit.py            # 30 programs, seed 0
    python3 scripts/check_audit.py 1000 7     # 1000 programs, seed 7
"""

import os
import random
import re
import subprocess
import sys
import tempfile
import warnings

HERE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.dirname(HERE)
sys.path.insert(0, HERE)
sys.path.insert(0, ROOT)
sys.path.insert(0, os.path.join(ROOT, "runtime"))

import numpy as np  # noqa: E402
import pandas as pd  # noqa: E402

import check_random_leaks as c  # noqa: E402
import diff_emit as d  # noqa: E402
import hitherto  # noqa: E402
import hto_rt  # noqa: E402
from hitherto import checker  # noqa: E402


def same(got, want, what):
    if got != want:
        raise SystemExit("%s: got %r, wanted %r" % (what, got, want))


def one_stock(n=400):
    rng = np.random.default_rng(3)
    close = 100 * np.exp(np.cumsum(rng.normal(0, 0.01, n)))
    return pd.DataFrame({"high": close * 1.01, "low": close * 0.99, "close": close,
                         "volume": rng.integers(100, 9999, n)}, index=pd.date_range("2020-01-01", periods=n))


def many_stocks():
    """Four stocks in one long table: one lists late, one stops early."""
    base = one_stock()
    parts = [base.assign(ticker=t, close=base.close * k).iloc[a:b]
             for t, k, a, b in (("A", 1, 0, 400), ("B", 2, 0, 250), ("C", 3, 120, 400), ("D", 0.5, 0, 400))]
    return pd.concat(parts).rename_axis("date").reset_index().sort_values(["date", "ticker"], ignore_index=True)


def honest(t):
    c = t["close"]
    return pd.DataFrame({
        "ret": c.pct_change(), "mean": c.rolling(20).mean(), "z": (c - c.expanding().mean()) / c.expanding().std(),
        "ewm": c.ewm(halflife=5).std(), "stoch": (c - c.rolling(14).min()) / (c.rolling(14).max() - c.rolling(14).min()),
        "up": c > c.shift(1), "word": np.where(c > c.shift(1), "up", "down"), "volume": t["volume"].rolling(3).sum()})


# name: (function of a table, steps ahead or None, reach, changes that must show it)
LEAKS = {
    "a lead": (lambda t: t.close.shift(-1), 1, "fixed", {"values", "end", "gaps"}),
    "a lead of five": (lambda t: t.close.shift(-5) / t.close, 5, "fixed", {"values", "end", "gaps"}),
    "a centred window": (lambda t: t.close.rolling(11, center=True).mean(), 5, "fixed", {"values", "end", "gaps"}),
    "a z-score over the table": (lambda t: (t.close - t.close.mean()) / t.close.std(), None, "whole", {"values", "end", "gaps"}),
    "a range over the table": (lambda t: (t.close - t.close.min()) / (t.close.max() - t.close.min()), None, "whole", {"values"}),
    "a rank over the table": (lambda t: t.close.rank(pct=True), None, "whole", {"values", "end", "gaps"}),
    "a warm-up filled from behind": (lambda t: t.close.rolling(20).mean().bfill(), None, "start", {"values"}),
    "bins over the table": (lambda t: pd.qcut(t.close, 4, labels=list("abcd")).astype(str), None, "whole", {"values"}),
    "how much data is left": (lambda t: pd.Series(np.arange(len(t))[::-1], t.index), None, "whole", {"end", "gaps"}),
    "a bar stamped at its start": (lambda t: t.close.resample("W", label="left").last(), 7, "fixed", {"values"}),
    "a numpy array": (lambda t: np.append(t.close.to_numpy()[1:], np.nan), 1, "fixed", {"values", "end", "gaps"}),
}
FULL_RANGE = {"how much data is left"}  # not one later value matters to it


def by_hand():
    table = one_stock()
    before = table.copy(deep=True)
    report = hitherto.audit(honest, table)
    same((report.ok, report.leaks, report.untested), (True, [], {}), "honest features")
    same(sorted(report.clean), sorted(honest(table).columns), "honest features tested")
    pd.testing.assert_frame_equal(table, before)
    for name, (fn, ahead, reach, changes) in LEAKS.items():
        report = hitherto.audit(fn, table)
        found = [k for k in report.leaks if k.column != "<rows>"]
        same(len(found), 1, name)
        leak = found[0]
        same(leak.reach, reach, name + ", reach")
        if ahead is not None:
            same(leak.ahead, ahead, name + ", steps ahead")
        if not changes <= set(leak.changes):
            raise SystemExit("%s was seen by %s and not by all of %s" % (name, leak.changes, sorted(changes)))
        if name in FULL_RANGE:
            same("values" in leak.changes, False, name + ", later values")
        same("reads the future" in report.text(), True, name + ", text")
        # The example is a real one: the first value is what the function gives on the data as it is.
        cut, stamp, was, now = leak.example
        value = fn(table)
        value = pd.Series(value, table.index) if isinstance(value, np.ndarray) else value
        same(str(value.loc[stamp]) == str(was) or (was is None and pd.isna(value.loc[stamp])), True, name + ", example")
        same(stamp <= cut and was != now, True, name + ", example moved")
        try:
            report.raise_if_leaky()
        except hitherto.ReadsTheFuture:
            pass
        else:
            raise SystemExit("raise_if_leaky() let %s through" % name)
    # One leak among honest columns is the only one named, and a label is let be.
    mixed = lambda t: honest(t).assign(target=t.close.shift(-3))  # noqa: E731
    same([k.column for k in hitherto.audit(mixed, table).leaks], ["target"], "one leak among honest columns")
    report = hitherto.audit(mixed, table, labels="target")
    same((report.ok, report.labels, "target" in report.clean), (True, ["target"], False), "a label")
    # A leak worth one part in ten thousand, and one that only a new high shows.
    same(len(hitherto.audit(lambda t: t.close + 1e-4 * t.close.shift(-1).fillna(t.close), table).leaks), 1, "a faint leak")
    falling = table.sort_values("close", ascending=False).set_axis(table.index)
    same(hitherto.audit(lambda t: t.close / t.close.max(), falling).leaks[0].changes, ["values"], "a high that only a higher one moves")
    # A function may write on what it is given, and may start with something else while it has too few rows.
    def writes(t):
        t["ret"] = t.close.diff()
        t["close"] = t.close.shift(1)
        return t[["ret", "close"]]

    same(hitherto.audit(writes, table).ok, True, "a function that writes on its argument")
    pd.testing.assert_frame_equal(table, before)
    same(hitherto.audit(lambda t: t.close.rolling(20).mean() if len(t) >= 20 else t.close, table).ok, True, "a function that needs 20 rows")
    # Bars stamped at their end are honest.
    same(hitherto.audit(lambda t: t.close.resample("W").last(), table).ok, True, "weekly bars stamped at their end")
    return len(LEAKS)


def stocks():
    table = many_stocks()

    def features(t):
        t = t.sort_values(["ticker", "date"])
        by = t.groupby("ticker")
        t["ret"] = by.close.pct_change()
        t["rank"] = t.groupby("date").ret.rank(pct=True)
        t["breadth"] = t.groupby("date").ticker.transform("count")
        t["days"] = by.date.transform("count")
        t["survivor"] = by.date.transform("max") == t.date.max()
        t["next"] = by.close.shift(-1) / t.close - 1
        return t.reset_index(drop=True)  # the row numbers mean nothing now, and the dates do

    how = {"time": "date", "symbol": "ticker", "labels": ["next"]}
    report = hitherto.audit(features, table, **how)
    same({k.column: ("values" in k.changes, k.reach) for k in report.leaks},
         {"days": (False, "whole"), "survivor": (False, "whole")}, "a long table")
    for good in ("ret", "rank", "breadth", "close"):
        same(good in report.clean, True, "%s in a long table" % good)
    # Without the label's rows, and with stocks as an index level or as columns.
    same([k.column for k in hitherto.audit(lambda t: features(t).dropna(), table, **how).leaks], ["days", "survivor"],
         "a long table without unlabelled rows")
    same("<rows>" in [k.column for k in hitherto.audit(lambda t: features(t).dropna()[["date", "ticker", "ret"]], table,
                                                       time="date", symbol="ticker").leaks], True, "rows dropped for want of a label")
    indexed = table.set_index(["date", "ticker"])
    report = hitherto.audit(lambda t: pd.DataFrame({"ret": t.groupby("ticker").close.pct_change(),
                                                    "days": t.groupby("ticker").close.transform("count")}), indexed, symbol="ticker")
    same(([k.column for k in report.leaks], report.clean), (["days"], ["ret"]), "stocks as an index level")
    wide = table.pivot(index="date", columns="ticker", values="close")
    report = hitherto.audit(lambda t: t.dropna(axis=1).pct_change(), wide)
    same({k.column for k in report.leaks} >= {"B"}, True, "stocks kept only if they last to the end")
    same(hitherto.audit(lambda t: t.pct_change(fill_method=None).rank(axis=1), wide).ok, True, "ranks across a wide table")
    # What a stock is stays so: a row is never given another stock's sector.
    sectors = table.assign(sector=table.ticker.map({"A": "bank", "B": "mine", "C": "shop", "D": "bank"}))
    same(hitherto.audit(lambda t: t.assign(n=t.groupby("ticker").sector.transform("nunique")), sectors, time="date", symbol="ticker").leaks,
         [], "a stock's sector")
    # All of these stocks trade to the last day, so only one that stops shows the leak.
    lasting = table[table.ticker != "B"]
    report = hitherto.audit(lambda t: t.assign(alive=t.groupby("ticker").date.transform("max") > t.date.max() - pd.Timedelta(days=30)),
                            lasting, time="date", symbol="ticker")
    same([(k.column, k.changes) for k in report.leaks], [("alive", ["gaps"])], "survivors where all survive")
    # Two tables, joined as of the time and joined with the nearest.
    news = pd.DataFrame({"mood": np.random.default_rng(4).normal(size=90)}, index=pd.date_range("2020-01-02 12:00", periods=90, freq="4D"))
    for direction, ok in (("backward", True), ("nearest", False)):
        report = hitherto.audit(lambda x: pd.merge_asof(x["prices"], x["news"], left_index=True, right_index=True, direction=direction),
                                {"prices": one_stock(), "news": news})
        same((report.ok, "mood" in report.clean), (ok, ok), "a %s join" % direction)


def refusals():
    table = one_stock()
    report = hitherto.audit(lambda t: pd.DataFrame({"ret": t.close.pct_change(), "day": t.index.dayofweek, "none": np.nan}, t.index), table)
    same((report.ok, report.clean, sorted(report.untested)), (True, ["ret"], ["day", "none"]), "columns that cannot be tested")
    report = hitherto.audit(lambda t: t.close.rolling(300).mean(), table, cuts=["2020-03-01", "2020-07-01"])
    same((report.ok, report.clean, "no value" in report.untested["close"]), (False, [], True), "a window longer than any cut")
    # A function that ignores its argument never changes, and that is no pass.
    report = hitherto.audit(lambda t: table.close.shift(-1), table)
    same((report.ok, report.clean, list(report.untested)), (False, [], ["close"]), "a function that ignores its argument")
    same("nothing could be tested" in report.text(), True, "the text for a function that ignores its argument")
    report = hitherto.audit(lambda t: t.close.tail(14), table)
    same((report.leaks, "latest rows" in report.text()), ([], True), "a function that gives its latest rows")
    noise = np.random.default_rng(0)
    report = hitherto.audit(lambda t: pd.DataFrame({"x": noise.normal(size=len(t)), "r": t.close.diff()}, t.index), table)
    same((report.ok, report.unstable, report.clean), (False, ["x"], ["r"]), "a function with its own noise")

    def fragile(t):
        if len(t) < 300:
            raise RuntimeError("too short")
        return t.close.diff()

    report = hitherto.audit(fragile, table)
    same((report.ok, len(report.failed) > 0, "too short" in report.text()), (True, True, True), "runs that stop")

    def library(t):
        """As pandas-ta does it: the table itself if there are too few rows for the window."""
        return t.close.rolling(100).mean().rename("sma") if len(t) >= 100 else t

    report = hitherto.audit(library, table)
    same((report.ok, report.clean, "other columns" in report.text()), (True, ["sma"], True), "a function that needs 100 rows")
    dummies = table.assign(kind=["a"] * 390 + ["new"] * 10)
    report = hitherto.audit(lambda t: pd.get_dummies(t.kind).astype(float), dummies)
    same("new" in [k.column for k in report.leaks], True, "a column for a word that comes later")

    wrong = [
        (lambda: hitherto.audit(honest, 5), TypeError, "Series or DataFrame"),
        (lambda: hitherto.audit(lambda t: 1.0, table), TypeError, "has to give"),
        (lambda: hitherto.audit(lambda t: t.close.to_numpy()[5:], table), TypeError, "rows have no times"),
        (lambda: hitherto.audit(lambda t: t.close.describe(), table), TypeError, "cannot be put in time"),
        (lambda: hitherto.audit(honest, table.head(2)), ValueError, "at least 3"),
        (lambda: hitherto.audit(honest, table, labels=["nope"]), ValueError, "does not give back"),
        (lambda: hitherto.audit(honest, table, time="when"), ValueError, "'when'"),
        (lambda: hitherto.audit(honest, table, symbol="ticker"), ValueError, "'ticker'"),
        (lambda: hitherto.audit(honest, many_stocks()), ValueError, "time='date'"),
        (lambda: hitherto.audit(honest, table, cuts=["2019-01-01"]), ValueError, "one side"),
        (lambda: hitherto.audit(lambda t: honest(t) if len(t) == 400 and t.equals(table) else 1 / 0, table), RuntimeError, "nothing was tested"),
    ]
    for call, kind, words in wrong:
        try:
            call()
        except kind as e:
            same(words in str(e), True, "the message %r has %r" % (str(e), words))
        else:
            raise SystemExit("nothing stopped a call that should say %r" % words)
    return len(wrong)


def command_line():
    """The same from a shell, with a file of functions and a CSV."""
    with tempfile.TemporaryDirectory() as folder:
        many_stocks().to_csv(os.path.join(folder, "prices.csv"), index=False)
        with open(os.path.join(folder, "features.py"), "w") as f:
            f.write("import helper\n\ndef good(t):\n    return t.assign(r=t.groupby('ticker').close.pct_change())\n\n"
                    "def bad(t):\n    return t.assign(r=t.groupby('ticker').close.shift(helper.BACK))\n")
        with open(os.path.join(folder, "helper.py"), "w") as f:
            f.write("BACK = -1\n")

        def call(*args):
            env = dict(os.environ, PYTHONPATH=os.pathsep.join([ROOT, os.path.join(ROOT, "runtime")]))
            p = subprocess.run([sys.executable, "-m", "hitherto", "--audit"] + list(args), capture_output=True, text=True, env=env)
            return p.returncode, p.stdout, p.stderr

        at = [os.path.join(folder, "prices.csv"), "--time", "date", "--symbol", "ticker"]
        code, out, err = call(os.path.join(folder, "features.py") + ":good", *at)
        same((code, "no leak found" in out, err), (0, True, ""), "--audit on an honest function")
        code, out, err = call(os.path.join(folder, "features.py") + ":bad", *at)
        same((code, "r reads the future" in out), (1, True), "--audit on a leak")
        same(call(os.path.join(folder, "features.py") + ":bad", *at, "--label", "r")[0], 0, "--audit with a label")
        for args, words in (((os.path.join(folder, "features.py") + ":none", *at), "no function"),
                            ((os.path.join(folder, "gone.py") + ":good", *at), "no such file"),
                            ((os.path.join(folder, "features.py"), *at), "usage"),
                            ((os.path.join(folder, "features.py") + ":good", *at, "--what"), "usage")):
            code, out, err = call(*args)
            same((code, words in err), (2, True), "--audit %s says %r (it said %r)" % (" ".join(args[-1:]), words, err))


# --- random programs ---

def inputs_of(decls, data):
    out = {}
    for decl in decls:
        value = data[decl["name"]]
        out[decl["name"]] = {k: d.to_series(rows) for k, rows in value.items()} if isinstance(value, d.eval_ref.Panel) else d.to_series(value)
    return out


def random_programs(count, seed):
    """Programs over streams and panels whose inputs are known at their stamps."""
    honest_outputs = late_outputs = caught = not_tested = programs = 0
    missed = []
    i = 0
    while programs < count:
        rng = random.Random("audit %d %d" % (seed, i))
        i += 1
        src, decls = c.random_program(rng)
        if re.search(r"\b(as_of|known_then|latest_revision|u|v|k)\b", src.split("\ninput k : Num\n")[1]):
            continue  # inputs that are not series with a stamp for each row
        keep = [x for x in decls if x["type_struct"][0] in ("stream", "panel")]
        src = re.sub(r"(?m)^input (\w+) : (\w+)\[([^,\]]+), lag [^\]]+\]", r"input \1 : \2[\3, lag 0ms]", src)
        src = re.sub(r"(?m)^input (rev|rev_s|k|u|v) : .*\n", "", src)
        src = re.sub(r"(?m)^fn known_then.*\n", "", src)
        for x in keep:
            x["type_struct"] = x["type_struct"][:2] + (0,)
        try:
            lags = {x["name"]: v[2] for x, v in hitherto.api._checked(src, "random.hto") if x["word"] == "label"}
        except hitherto.CompileError as e:
            raise SystemExit("%s\n%s" % (src, e))
        code = {}
        exec(compile(hitherto.compile(src).python, "random.hto", "exec"), code)
        data = inputs_of(keep, d.random_inputs(rng, keep, d.random_cut(rng)))

        def fn(x, code=code):
            return code["run"](**x)["labels"]

        try:
            with warnings.catch_warnings():
                warnings.simplefilter("ignore")
                report = hitherto.audit(fn, data, seed=seed)
        except (hto_rt.TooManyBars, ValueError, RuntimeError) as e:
            if isinstance(e, ValueError) and "at least 3" not in str(e):
                raise SystemExit("%s\n%s" % (src, e))
            continue
        programs += 1
        flagged = {k.column.split(".")[0] for k in report.leaks if k.column != "<rows>"}
        tested = flagged | {k.split(".")[0] for k in report.clean}
        for name, lag in lags.items():
            if checker.lag_at_most(lag, 0):
                honest_outputs += name in tested
                if name in flagged:
                    raise SystemExit("%s\naudit flagged `%s`, of lag %s:\n%s" % (src, name, c.text_of(lag), report.text()))
            elif name in tested:
                late_outputs += 1
                caught += name in flagged
                if name not in flagged:
                    missed.append((c.text_of(lag) if lag != checker.FUTURE else "future", re.search(r"(?m)^label %s = (.*)$" % name, src)[1]))
            else:
                not_tested += 1
    return programs, honest_outputs, late_outputs, caught, missed


def main():
    count = int(sys.argv[1]) if len(sys.argv) > 1 else 30
    seed = int(sys.argv[2]) if len(sys.argv) > 2 else 0
    leaks = by_hand()
    stocks()
    wrong = refusals()
    command_line()
    programs, good, late, caught, missed = random_programs(count, seed)
    if os.environ.get("SHOW_MISSED"):
        for m in missed:
            print("  missed %s: %s" % m)
    if not good or caught < 0.5 * late:
        raise SystemExit("audit caught %d of %d outputs of a lag above zero" % (caught, late))
    print("audit: %d leaks by hand found with their reach, %d wrong calls refused; on %d random programs none of %d outputs "
          "with a lag of zero or less was flagged, and %d of %d with a lag above zero were" % (leaks, wrong, programs, good, caught, late))


if __name__ == "__main__":
    main()
