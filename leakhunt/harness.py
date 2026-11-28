"""Changed-future test for technical-indicator libraries.

Every indicator is called on its default arguments, the documented way,
on two price tables that agree on every row up to a cut and differ on
every row after it. An output row at or before the cut that differs
between the two runs depends on data that did not exist yet.

Each indicator is tried at three cuts on each of three seeds. For each
indicator that differs anywhere, the script reports how many rows moved,
the last row (counted from the start) that moved, and the largest move,
so a fault confined to a warm-up at the start can be told apart from one
that reaches every row.

Needs the five libraries installed (pip install ta pandas-ta finta
stockstats technical). ta has no wheel; to use its unpacked source instead
of installing it, set TA_SOURCE to the folder that holds its `ta` package.
Writes results.json in the current folder. Usage:
    python leakhunt/harness.py
"""

import contextlib
import io
import inspect
import json
import os
import sys
import warnings

if os.environ.get("TA_SOURCE"):
    sys.path.insert(0, os.environ["TA_SOURCE"])  # ta 0.11.0 has no wheel; its pure-Python source, unbuilt

import numpy as np
import pandas as pd

warnings.filterwarnings("ignore")

N = 600
CUTS = (5, 15, 40, 100, 300, 500)  # early cuts see a leak that reads only a few rows ahead, as a backward-filled warm-up does
SEEDS = (0, 1, 2)


def table(seed, cut=None, other=None):
    """OHLCV with a daily index. With `cut` and `other`, rows after the cut
    come from a second random path that continues from the same close."""
    def path(rng, n, start):
        r = rng.normal(0, 0.02, n)
        close = start * np.exp(np.cumsum(r))
        openp = np.concatenate(([start], close[:-1])) * np.exp(rng.normal(0, 0.003, n))
        high = np.maximum(openp, close) * np.exp(np.abs(rng.normal(0, 0.01, n)))
        low = np.minimum(openp, close) * np.exp(-np.abs(rng.normal(0, 0.01, n)))
        vol = rng.lognormal(10, 0.5, n).round()
        return np.column_stack([openp, high, low, close, vol])
    rows = path(np.random.RandomState(seed), N, 100.0)
    if cut is not None:
        rows[cut + 1:] = path(np.random.RandomState(other), N - cut - 1, rows[cut, 3])
    index = pd.date_range("2020-01-01", periods=N, freq="D")
    return pd.DataFrame(rows, index=index, columns=["open", "high", "low", "close", "volume"])


def frame(out, index):
    """Any indicator output as a float DataFrame on the input's index."""
    if isinstance(out, tuple):
        out = pd.concat([frame(o, index) for o in out], axis=1)
    if isinstance(out, pd.Series):
        out = out.to_frame()
    if not isinstance(out, pd.DataFrame):
        return None
    out = out.reindex(index)
    keep = [c for c in out.columns if pd.api.types.is_numeric_dtype(out[c]) or pd.api.types.is_bool_dtype(out[c])]
    out = out[keep].astype("float64")
    out.columns = [str(c) for c in out.columns]
    return out


def moved(a, b, cut):
    """(rows moved at or before the cut, last such row, largest move)."""
    a, b = a.iloc[: cut + 1], b.iloc[: cut + 1]
    cols = [c for c in a.columns if c in b.columns]
    x, y = a[cols].to_numpy(), b[cols].to_numpy()
    nan_x, nan_y = np.isnan(x), np.isnan(y)
    with np.errstate(invalid="ignore"):
        tol = 1e-9 * np.maximum(1.0, np.maximum(np.abs(np.nan_to_num(x)), np.abs(np.nan_to_num(y))))
        diff = (nan_x != nan_y) | (~nan_x & ~nan_y & (np.abs(x - y) > tol))
    rows = np.where(diff.any(axis=1))[0]
    if not len(rows):
        return 0, None, 0.0
    with np.errstate(invalid="ignore"):
        size = np.nanmax(np.where(diff & ~nan_x & ~nan_y, np.abs(x - y), 0.0))
    return int(len(rows)), int(rows.max()), float(size)


def quiet(fn, *a, **k):
    with contextlib.redirect_stdout(io.StringIO()), contextlib.redirect_stderr(io.StringIO()):
        return fn(*a, **k)


# --- the libraries, each as a list of (name, function of a table) ---

def ta_calls():
    import ta
    calls = []
    for module in (ta.trend, ta.momentum, ta.volatility, ta.volume, ta.others):
        for cname, cls in inspect.getmembers(module, inspect.isclass):
            if cls.__module__ != module.__name__ or cname.startswith("_"):
                continue
            params = inspect.signature(cls.__init__).parameters
            need = [p for p in params if p not in ("self",) and params[p].default is inspect.Parameter.empty]
            if not set(need) <= {"open", "high", "low", "close", "volume"}:
                continue
            methods = [m for m, _ in inspect.getmembers(cls, inspect.isfunction) if not m.startswith("_")]
            def call(df, cls=cls, need=need, methods=methods):
                obj = cls(**{p: df[p] for p in need})
                return pd.concat({m: getattr(obj, m)() for m in methods}, axis=1)
            calls.append(("ta." + cname, call))
    return calls


def pandas_ta_calls():
    import pandas_ta  # noqa: F401
    names = pd.DataFrame().ta.indicators(as_list=True)
    return [("pandas_ta." + n, lambda df, n=n: getattr(df.copy().ta, n)()) for n in names]


def finta_calls():
    from finta import TA
    return [("finta." + n, lambda df, n=n: getattr(TA, n)(df.copy())) for n in dir(TA) if n.isupper()]


def stockstats_calls():
    import stockstats
    names = sorted(n[5:] for n in dir(stockstats.StockDataFrame) if n.startswith("_get_"))
    names = [n for n in names if n not in (
        "agg_axis", "axis", "axis_name", "axis_number", "axis_resolvers", "block_manager_axis", "bool_data",
        "cleaned_column_resolvers", "column_array", "handler", "index_resolvers", "item",
        "label_or_level_values", "numeric_data", "value", "values_for_csv", "num")]
    def call(df, n):
        s = stockstats.wrap(df.copy())
        return s[n]
    return [("stockstats." + n, lambda df, n=n: call(df, n)) for n in names]


def technical_calls():
    import technical.indicators as ti
    calls = []
    for n, f in inspect.getmembers(ti, inspect.isfunction):
        if not f.__module__.startswith("technical"):
            continue
        params = inspect.signature(f).parameters
        first = next(iter(params))
        need = [p for p in params if params[p].default is inspect.Parameter.empty]
        if need != [first]:
            continue
        calls.append(("technical." + n, lambda df, f=f: f(df.copy())))
    return calls


LIBRARIES = {
    "ta": ta_calls, "pandas_ta": pandas_ta_calls, "finta": finta_calls,
    "stockstats": stockstats_calls, "technical": technical_calls,
}


def main():
    results, broken = {}, {}
    for lib, make in LIBRARIES.items():
        for name, call in make():
            record = {"cuts": []}
            try:
                for seed in SEEDS:
                    base = table(seed)
                    a = frame(quiet(call, base), base.index)
                    if a is None or a.shape[1] == 0:
                        raise ValueError("no numeric output")
                    for cut in CUTS:
                        changed = table(seed, cut, 1000 + seed * 10 + cut)
                        b = frame(quiet(call, changed), changed.index)
                        n, last, size = moved(a, b, cut)
                        record["cuts"].append({"seed": seed, "cut": cut, "rows": n, "last_row": last, "largest": size})
            except Exception as e:  # noqa: BLE001
                broken[name] = "%s: %s" % (type(e).__name__, str(e)[:120])
                continue
            results[name] = record
    json.dump({"results": results, "broken": broken}, open("results.json", "w"), indent=1)
    leaky = {k: v for k, v in results.items() if any(c["rows"] for c in v["cuts"])}
    print("indicators run: %d, failed to run on defaults: %d, with a row that moved: %d"
          % (len(results), len(broken), len(leaky)))
    for k, v in sorted(leaky.items()):
        rows = [c["rows"] for c in v["cuts"]]
        last = [c["last_row"] for c in v["cuts"] if c["last_row"] is not None]
        print("  %-40s rows moved %s  last row moved %s  largest %.3g" % (
            k, rows, sorted(set(last)), max(c["largest"] for c in v["cuts"])))


if __name__ == "__main__":
    main()
