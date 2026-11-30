#!/usr/bin/env python3
"""Verification suite for hitherto/lint.py (static Python/pandas look-ahead linter).

Checks four things:
  1. Unit cases: finta STOCHRSI (leaky vs fixed), freqtrade minmax (leaky vs
     expanding), every supported look-ahead operator, shift repair vs
     irreparable `future`, multi-hop variable and DataFrame column tracking,
     and causal operations that must produce zero false positives (rolling,
     expanding, ewm, ffill, axis=1, scalar built-ins).
  2. CLI (`python3 -m hitherto --lint`): exit codes and formatted output.
  3. Dynamic changed-future cross-check: 16 executable pandas pipelines (8
     honest, 8 leaky) checked statically by `hitherto.lint` and dynamically by
     changing rows after a cut on synthetic DataFrames.
  4. Planted bugs: 14 deliberate mutations of `hitherto/lint.py` run in memory;
     all 14 must be caught by checks 1-3.

Usage, from the repo root:
    python3 scripts/check_lint.py
"""

import json
import os
import subprocess
import sys
import tempfile

HERE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.dirname(HERE)
sys.path.insert(0, ROOT)

import hitherto  # noqa: E402
from hitherto import linter as lint_mod  # noqa: E402


# --- 1. Static unit cases ---

FINTA_STOCHRSI_LEAK = """
import pandas as pd

class TA:
    @classmethod
    def STOCHRSI(cls, ohlc, rsi_period=14, stoch_period=14):
        rsi = cls.RSI(ohlc, rsi_period)
        return pd.Series(
            ((rsi - rsi.min()) / (rsi.max() - rsi.min())).rolling(window=stoch_period).mean(),
            name="stochrsi",
        )
"""

FINTA_STOCHRSI_FIXED = """
import pandas as pd

class TA:
    @classmethod
    def STOCHRSI(cls, ohlc, rsi_period=14, stoch_period=14):
        rsi = cls.RSI(ohlc, rsi_period)
        low = rsi.rolling(window=stoch_period).min()
        high = rsi.rolling(window=stoch_period).max()
        return pd.Series(
            ((rsi - low) / (high - low)).rolling(window=stoch_period).mean(),
            name="stochrsi",
        )
"""

FREQTRADE_MINMAX_LEAK = """
def populate_indicators(self, dataframe, metadata):
    dataframe["rsi"] = ta.RSI(dataframe)
    dataframe["scaled"] = (dataframe["rsi"] - dataframe["rsi"].min()) / (
        dataframe["rsi"].max() - dataframe["rsi"].min()
    )
    return dataframe
"""

FREQTRADE_MINMAX_HONEST = """
def populate_indicators(self, dataframe, metadata):
    dataframe["rsi"] = ta.RSI(dataframe)
    lo = dataframe["rsi"].expanding().min()
    hi = dataframe["rsi"].expanding().max()
    dataframe["scaled"] = (dataframe["rsi"] - lo) / (hi - lo)
    return dataframe
"""

MUST_CATCH = [
    ("finta STOCHRSI leak", FINTA_STOCHRSI_LEAK, "future", ("whole-series .min()", "whole-series .max()")),
    ("freqtrade minmax leak", FREQTRADE_MINMAX_LEAK, "future", ("whole-series .min()", "whole-series .max()")),
    (
        "negative shift",
        'def f(df):\n    df["y"] = df["close"].shift(-1)\n',
        1,
        ("shift(-1)",),
    ),
    (
        "under-repaired shift",
        'def f(df):\n    df["y"] = df["close"].shift(-3).shift(1)\n',
        2,
        ("shift(-3)",),
    ),
    (
        "future cannot be repaired by shift",
        'def f(df):\n    z = (df["c"] - df["c"].mean()) / df["c"].std()\n    df["z"] = z.shift(50)\n',
        "future",
        ("whole-series .mean()", "whole-series .std()"),
    ),
    (
        "centred rolling window",
        'def f(df):\n    df["ma"] = df["close"].rolling(10, center=True).mean()\n',
        5,
        ("rolling(..., center=True)",),
    ),
    (
        "negative diff",
        'def f(df):\n    df["d"] = df["close"].diff(-2)\n',
        2,
        ("diff(-2)",),
    ),
    (
        "negative pct_change",
        'def f(df):\n    df["r"] = df["close"].pct_change(-1)\n',
        1,
        ("pct_change(-1)",),
    ),
    (
        "bfill",
        'def f(df):\n    df["x"] = df["close"].bfill()\n',
        "future",
        (".bfill()",),
    ),
    (
        "fillna method=bfill",
        'def f(df):\n    df["x"] = df["close"].fillna(method="bfill")\n',
        "future",
        ('fillna(method="bfill")',),
    ),
    (
        "resample label=left",
        'def f(s):\n    return s.resample("1min", label="left").last()\n',
        1,
        ('resample(..., label="left")',),
    ),
    (
        "merge_asof forward",
        'import pandas as pd\ndef f(a, b):\n    return pd.merge_asof(a, b, on="ts", direction="forward")\n',
        "future",
        ('merge_asof(..., direction="forward")',),
    ),
    (
        "sklearn fit_transform",
        'def f(df, scaler):\n    df["x"] = scaler.fit_transform(df[["close"]])\n',
        "future",
        (".fit_transform(...)",),
    ),
    (
        "numpy whole-series mean",
        'import numpy as np\ndef f(df):\n    df["z"] = df["close"] - np.mean(df["close"])\n',
        "future",
        ("whole-series np.mean()",),
    ),
    (
        "multi-hop variable and column propagation",
        'def f(df):\n    df["a"] = df["close"].shift(-2)\n    tmp = df["a"] * 3\n    df["b"] = tmp + 1\n',
        2,
        ("shift(-2)",),
    ),
    (
        "column propagation with partial shift repair",
        'def f(df):\n    df["a"] = df["close"].shift(-2)\n    df["b"] = df["a"].shift(1)\n',
        1,
        ("shift(-2)",),
    ),
    (
        "conditional branch leak",
        'def f(df, flag):\n    x = df["close"]\n    if flag:\n        x = df["close"].shift(-1)\n    df["out"] = x\n',
        1,
        ("shift(-1)",),
    ),
    (
        "interprocedural leaky helper",
        'def normalize(s):\n    return (s - s.min()) / (s.max() - s.min())\n'
        'def populate(df):\n    df["scaled"] = normalize(df["rsi"])\n',
        "future",
        ("whole-series .min()", "whole-series .max()"),
    ),
    (
        "interprocedural method helper",
        'class Strat:\n    def _scale(self, s):\n        return (s - s.mean()) / s.std()\n'
        '    def run(self, df):\n        df["z"] = self._scale(df["close"])\n',
        "future",
        ("whole-series .mean()", "whole-series .std()"),
    ),
    (
        "interprocedural pass-through helper propagates caller lag",
        'def double(x):\n    return x * 2\n'
        'def f(df):\n    a = df["close"].shift(-2)\n    df["out"] = double(a)\n',
        2,
        ("shift(-2)",),
    ),
    (
        "interprocedural in-place DataFrame helper",
        'def add_bad(frame):\n    frame["a"] = frame["close"].shift(-2)\n'
        'def f(df):\n    add_bad(df)\n    df["b"] = df["a"].shift(1)\n',
        1,
        ("shift(-2)",),
    ),
    (
        "ignore comment inside string literal does not suppress",
        'def f(df):\n    msg = "# hitherto: ignore"\n    df["y"] = df["close"].shift(-1)\n',
        1,
        ("shift(-1)",),
    ),
    (
        "inline ignore on target assignment still catches downstream feature reuse",
        'def f(df):\n    raw = df["close"].shift(-1)\n    df["y"] = raw  # hitherto: ignore\n    df["feat"] = df["y"] * 2\n',
        1,
        ("shift(-1)",),
    ),
    (
        "polars with_columns negative shift alias",
        'import polars as pl\ndef f(df):\n    return df.with_columns(pl.col("close").shift(-1).alias("y"))\n',
        1,
        ("shift(-1)",),
    ),
    (
        "polars with_columns keyword shift n=-2",
        'import polars as pl\ndef f(df):\n    return df.with_columns(bad=pl.col("close").shift(n=-2))\n',
        2,
        ("shift(-2)",),
    ),
    (
        "polars whole-column minmax in with_columns",
        'import polars as pl\ndef f(df):\n    return df.with_columns(((pl.col("rsi") - pl.col("rsi").min()) / (pl.col("rsi").max() - pl.col("rsi").min())).rolling_mean(14).alias("stochrsi"))\n',
        "future",
        ("whole-series .min()", "whole-series .max()"),
    ),
    (
        "polars backward_fill",
        'import polars as pl\ndef f(df):\n    return df.with_columns(x=pl.col("close").backward_fill())\n',
        "future",
        (".backward_fill()",),
    ),
    (
        "polars fill_null strategy=backward",
        'import polars as pl\ndef f(df):\n    return df.with_columns(x=pl.col("close").fill_null(strategy="backward"))\n',
        "future",
        ('fill_null(strategy="backward")',),
    ),
    (
        "polars join_asof strategy=forward",
        'def f(a, b):\n    return a.join_asof(b, on="ts", strategy="forward")\n',
        "future",
        ('join_asof(..., strategy="forward")',),
    ),
    (
        "interpolate reads future across gaps",
        'def f(df):\n    df["x"] = df["close"].interpolate()\n',
        "future",
        (".interpolate()",),
    ),
    (
        "polars multi-step column propagation with partial repair",
        'import polars as pl\ndef f(df):\n    df = df.with_columns(a=pl.col("close").shift(-2))\n    df = df.with_columns(b=pl.col("a").shift(1))\n    return df\n',
        1,
        ("shift(-2)",),
    ),
    (
        "train_test_split default shuffle=True",
        'from sklearn.model_selection import train_test_split\ndef f(X, y):\n    return train_test_split(X, y, test_size=0.2)\n',
        "future",
        ("train_test_split(...) without shuffle=False",),
    ),
    (
        "model_selection.train_test_split with shuffle=True",
        'from sklearn import model_selection\ndef f(X, y):\n    X_tr, X_te = model_selection.train_test_split(X, y, shuffle=True)\n',
        "future",
        ("train_test_split(...) without shuffle=False",),
    ),
    (
        "KFold on time series",
        'from sklearn.model_selection import KFold\ndef f():\n    cv = KFold(n_splits=5)\n    return cv\n',
        "future",
        ("KFold(...)",),
    ),
    (
        "ShuffleSplit on time series",
        'from sklearn.model_selection import ShuffleSplit\ndef f():\n    return ShuffleSplit(n_splits=5)\n',
        "future",
        ("ShuffleSplit(...)",),
    ),
    (
        "scaler.fit(X) before train_test_split(X, y, shuffle=False)",
        'from sklearn.model_selection import train_test_split\ndef f(scaler, X, y):\n    scaler.fit(X)\n    X_tr, X_te, y_tr, y_te = train_test_split(X, y, shuffle=False)\n',
        "future",
        ("scaler.fit(X) before train_test_split",),
    ),
]

MUST_ALLOW = [
    ("finta STOCHRSI fixed", FINTA_STOCHRSI_FIXED),
    ("freqtrade minmax expanding", FREQTRADE_MINMAX_HONEST),
    (
        "repaired finite shift",
        'def f(df):\n    df["x"] = df["close"].shift(-2).shift(2)\n',
    ),
    (
        "repaired centred window",
        'def f(df):\n    df["x"] = df["close"].rolling(10, center=True).mean().shift(5)\n',
    ),
    (
        "repaired resample label=left",
        'def f(s):\n    return s.resample("1min", label="left").last().shift(1)\n',
    ),
    (
        "trailing rolling, expanding, ewm, ffill",
        'def f(df):\n'
        '    df["ma"] = df["close"].rolling(20).mean()\n'
        '    df["lo"] = df["close"].expanding().min()\n'
        '    df["ema"] = df["close"].ewm(span=10).mean()\n'
        '    df["filled"] = df["close"].ffill().fillna(0)\n'
        '    df["ret"] = df["close"].pct_change(1)\n'
        '    df["d"] = df["close"].diff(1)\n'
        '    return df\n',
    ),
    (
        "cross-sectional axis=1 reduction",
        'import numpy as np\ndef f(df):\n'
        '    df["row_mean"] = df.mean(axis=1)\n'
        '    df["row_max"] = df.max(axis="columns")\n'
        '    df["np_row"] = np.mean(df, axis=1)\n'
        '    return df\n',
    ),
    (
        "backward merge_asof",
        'import pandas as pd\ndef f(a, b):\n    return pd.merge_asof(a, b, on="ts", direction="backward")\n',
    ),
    (
        "pre-fitted transform",
        'def f(df, scaler):\n    df["x"] = scaler.transform(df[["close"]])\n',
    ),
    (
        "scalar built-ins and literals",
        'def f(df):\n    n = max(1, 2) + min(3, 4)\n    k = [1, 2, 3]\n    df["x"] = df["close"].shift(n)\n',
    ),
    (
        "saved rolling window variable",
        'def f(df):\n    w = df["close"].rolling(14)\n    df["x"] = (df["close"] - w.min()) / (w.max() - w.min())\n',
    ),
    (
        "interprocedural repair helper",
        'def delay(x):\n    return x.shift(2)\n'
        'def f(df):\n    a = df["close"].shift(-2)\n    df["ok"] = delay(a)\n',
    ),
    (
        "interprocedural method repair helper",
        'class Strat:\n    def _delay(self, x):\n        return x.shift(2)\n'
        '    def run(self, df):\n        a = df["close"].shift(-2)\n        df["ok"] = self._delay(a)\n',
    ),
    (
        "recursive helper terminates cleanly",
        'def rec(x):\n    return rec(x)\n'
        'def f(df):\n    df["ok"] = rec(df["close"])\n',
    ),
    (
        "summary metrics dict and Sharpe ratio",
        'import numpy as np\ndef stats(r):\n    sharpe = r.mean() / r.std() * np.sqrt(252)\n    return {"min": float(r.min()), "max": float(r.max()), "sharpe": float(sharpe)}\n',
    ),
    (
        "inline ignore on leaky column assignment",
        'def f(df):\n    df["adj"] = df["close"].shift(-1)  # hitherto: ignore -- back-adjusted roll\n',
    ),
    (
        "inline ignore on intermediate operation propagates clean",
        'def f(df):\n    raw = df["close"].shift(-1)  # hitherto: ignore\n    df["adj"] = raw * 2\n',
    ),
    (
        "inline ignore on multiline return statement",
        'def f(s):\n    return (\n        (s - s.min()) / (s.max() - s.min())\n    )  # hitherto: ignore\n',
    ),
    (
        "polars causal rolling, ewm, forward_fill, and backward join_asof",
        'import polars as pl\ndef f(df, other):\n'
        '    df = df.with_columns(\n'
        '        ma=pl.col("close").rolling_mean(20),\n'
        '        ema=pl.col("close").ewm_mean(span=10),\n'
        '        filled=pl.col("close").forward_fill().fill_null(strategy="forward"),\n'
        '        ret=pl.col("close").pct_change(1),\n'
        '        d=pl.col("close").diff(1),\n'
        '    )\n'
        '    return df.join_asof(other, on="ts", strategy="backward")\n',
    ),
    (
        "polars repaired shift",
        'import polars as pl\ndef f(df):\n    return df.with_columns(ok=pl.col("close").shift(-2).shift(2))\n',
    ),
    (
        "polars inline ignore on with_columns",
        'import polars as pl\ndef f(df):\n    return df.with_columns(adj=pl.col("close").shift(-1))  # hitherto: ignore\n',
    ),
    (
        "chronological train_test_split with fit only on X_train",
        'from sklearn.model_selection import train_test_split, TimeSeriesSplit\n'
        'def f(scaler, X, y):\n'
        '    X_tr, X_te, y_tr, y_te = train_test_split(X, y, shuffle=False)\n'
        '    scaler.fit(X_tr)\n'
        '    X_te = scaler.transform(X_te)\n'
        '    cv = TimeSeriesSplit(n_splits=5)\n'
        '    return X_te, cv\n',
    ),
    (
        "inline ignore on KFold",
        'from sklearn.model_selection import KFold\ndef f():\n    return KFold(n_splits=5)  # hitherto: ignore\n',
    ),
]


def run_unit_cases(lint_fn):
    for label, src, want_lag, want_causes in MUST_CATCH:
        findings = lint_fn(src, path="<test>")
        if not findings:
            return "missed leak in %r" % label
        last = findings[-1]
        if last.lag != want_lag:
            return "%r: expected lag %r, got %r" % (label, want_lag, last.lag)
        cause_whats = [c.what for c in last.causes]
        for expected in want_causes:
            if expected not in cause_whats:
                return "%r: expected cause %r in %r" % (label, expected, cause_whats)
    for label, src in MUST_ALLOW:
        findings = lint_fn(src, path="<test>")
        if findings:
            return "false positive on %r:\n%s" % (label, "\n".join(f.format() for f in findings))
    # ignore_labels=True skips label-named targets but still flags features using them
    label_src = (
        'def make_labels(df):\n'
        '    df["fwd_ret"] = df["close"].shift(-1)\n'
        '    df["target_1d"] = df["close"].pct_change(-1)\n'
        '    df["y"] = df["close"].shift(-2)\n'
        '    df["futureClose"] = df["close"].shift(-1)\n'
        '    return df["close"].shift(-1)\n'
    )
    if not lint_fn(label_src, path="<test>"):
        return "expected label_src to be flagged without ignore_labels"
    if lint_fn(label_src, path="<test>", ignore_labels=True):
        return "ignore_labels=True failed to suppress label-named targets"
    label_reused_src = (
        'def f(df):\n'
        '    df["fwd_ret"] = df["close"].shift(-1)\n'
        '    df["signal"] = df["fwd_ret"] * 2\n'
    )
    reused = lint_fn(label_reused_src, path="<test>", ignore_labels=True)
    if len(reused) != 1 or reused[0].target != "df['signal']":
        return "ignore_labels=True must still flag feature reusing a label: %r" % (reused,)
    pl_label_src = (
        'import polars as pl\n'
        'def f(df):\n'
        '    df = df.with_columns(fwd_ret=pl.col("close").shift(-1))\n'
        '    df = df.with_columns(signal=pl.col("fwd_ret") * 2)\n'
        '    return df\n'
    )
    pl_reused = lint_fn(pl_label_src, path="<test>", ignore_labels=True)
    if len(pl_reused) != 1 or pl_reused[0].target != "df['signal']":
        return "ignore_labels=True on Polars must still flag feature reusing a label: %r" % (pl_reused,)
    return None


# --- 2. Dynamic changed-future cross-check ---

DYNAMIC_PIPELINES = [
    ("honest_rolling_mean", True, 'def pipe(df):\n    return df["c"].rolling(10).mean()\n'),
    ("honest_expanding_minmax", True,
     'def pipe(df):\n    lo = df["c"].expanding().min()\n    hi = df["c"].expanding().max()\n    return (df["c"] - lo) / (hi - lo)\n'),
    ("honest_ewm", True, 'def pipe(df):\n    return df["c"].ewm(span=10).mean()\n'),
    ("honest_shift_pos", True, 'def pipe(df):\n    return df["c"].shift(3)\n'),
    ("honest_diff_pos", True, 'def pipe(df):\n    return df["c"].diff(2)\n'),
    ("honest_pct_pos", True, 'def pipe(df):\n    return df["c"].pct_change(1)\n'),
    ("honest_ffill", True, 'def pipe(df):\n    return df["g"].ffill()\n'),
    ("honest_repaired_shift", True, 'def pipe(df):\n    return df["c"].shift(-2).shift(2)\n'),
    ("leak_shift_neg", False, 'def pipe(df):\n    return df["c"].shift(-2)\n'),
    ("leak_centred_rolling", False, 'def pipe(df):\n    return df["c"].rolling(11, center=True).mean()\n'),
    ("leak_whole_minmax", False, 'def pipe(df):\n    return (df["c"] - df["c"].min()) / (df["c"].max() - df["c"].min())\n'),
    ("leak_whole_zscore", False, 'def pipe(df):\n    return (df["c"] - df["c"].mean()) / df["c"].std()\n'),
    ("leak_bfill", False, 'def pipe(df):\n    return df["g"].bfill()\n'),
    ("leak_diff_neg", False, 'def pipe(df):\n    return df["c"].diff(-2)\n'),
    ("leak_pct_neg", False, 'def pipe(df):\n    return df["c"].pct_change(-2)\n'),
    ("leak_np_mean", False, 'import numpy as np\ndef pipe(df):\n    return df["c"] - np.mean(df["c"])\n'),
]


def run_dynamic_crosscheck(lint_fn):
    import numpy as np
    import pandas as pd

    rng = np.random.default_rng(28)
    n, cut = 300, 150
    c1 = 100.0 + np.cumsum(rng.normal(0, 1, n))
    c2 = c1.copy()
    c2[cut:] = c2[cut - 1] + np.cumsum(rng.normal(5.0, 10.0, n - cut))
    g1 = c1.copy()
    g1[cut - 3 : cut] = np.nan
    g2 = c2.copy()
    g2[cut - 3 : cut] = np.nan
    df1 = pd.DataFrame({"c": c1, "g": g1})
    df2 = pd.DataFrame({"c": c2, "g": g2})

    for name, expected_clean, src in DYNAMIC_PIPELINES:
        findings = lint_fn(src, path="<dyn>")
        is_clean = not findings
        if is_clean != expected_clean:
            return "dynamic case %s: lint said clean=%s, expected %s" % (name, is_clean, expected_clean)
        ns = {}
        exec(compile(src, name, "exec"), ns)
        out1 = ns["pipe"](df1).iloc[:cut]
        out2 = ns["pipe"](df2).iloc[:cut]
        same = out1.equals(out2)
        if expected_clean and not same:
            return "dynamic case %s: marked clean by lint, but rows before cut changed!" % name
        if not expected_clean and same:
            return "dynamic case %s: marked leaky by lint, but changed-future test saw no change" % name
    return None


# --- 3. CLI test ---


def run_cli_check():
    with tempfile.TemporaryDirectory() as tmp:
        clean_path = os.path.join(tmp, "clean.py")
        leak_path = os.path.join(tmp, "leak.py")
        bad_path = os.path.join(tmp, "bad.py")
        with open(clean_path, "w", encoding="utf-8") as f:
            f.write(FINTA_STOCHRSI_FIXED)
        with open(leak_path, "w", encoding="utf-8") as f:
            f.write(FINTA_STOCHRSI_LEAK)
        with open(bad_path, "w", encoding="utf-8") as f:
            f.write("def broken(:\n")

        p_clean = subprocess.run([sys.executable, "-m", "hitherto", "--lint", clean_path],
                                 cwd=ROOT, capture_output=True, text=True)
        if p_clean.returncode != 0 or "no look-ahead leaks found" not in p_clean.stdout:
            return "CLI clean failed: rc=%d out=%r err=%r" % (p_clean.returncode, p_clean.stdout, p_clean.stderr)

        p_leak = subprocess.run([sys.executable, "-m", "hitherto", "--lint", leak_path],
                                cwd=ROOT, capture_output=True, text=True)
        if p_leak.returncode != 1 or "whole-series .min()" not in p_leak.stderr:
            return "CLI leak failed: rc=%d out=%r err=%r" % (p_leak.returncode, p_leak.stdout, p_leak.stderr)

        p_bad = subprocess.run([sys.executable, "-m", "hitherto", "--lint", bad_path],
                               cwd=ROOT, capture_output=True, text=True)
        if p_bad.returncode != 1 or "Python syntax error" not in p_bad.stderr:
            return "CLI syntax error failed: rc=%d err=%r" % (p_bad.returncode, p_bad.stderr)

        p_miss = subprocess.run([sys.executable, "-m", "hitherto", "--lint", os.path.join(tmp, "nope.py")],
                                cwd=ROOT, capture_output=True, text=True)
        if p_miss.returncode != 2:
            return "CLI missing file failed: rc=%d" % p_miss.returncode

        # Directory scanning: clean dir (with ignored .venv leak) -> exit 0; nested leak -> exit 1
        clean_dir = os.path.join(tmp, "repo_clean")
        os.makedirs(os.path.join(clean_dir, "pkg"), exist_ok=True)
        os.makedirs(os.path.join(clean_dir, ".venv"), exist_ok=True)
        with open(os.path.join(clean_dir, "pkg", "ok.py"), "w", encoding="utf-8") as f:
            f.write(FINTA_STOCHRSI_FIXED)
        with open(os.path.join(clean_dir, ".venv", "ignored.py"), "w", encoding="utf-8") as f:
            f.write(FINTA_STOCHRSI_LEAK)
        p_dir_ok = subprocess.run([sys.executable, "-m", "hitherto", "--lint", clean_dir],
                                  cwd=ROOT, capture_output=True, text=True)
        if p_dir_ok.returncode != 0 or "scanned 1 Python file, no look-ahead leaks found" not in p_dir_ok.stdout:
            return "CLI clean dir failed: rc=%d out=%r err=%r" % (p_dir_ok.returncode, p_dir_ok.stdout, p_dir_ok.stderr)
        if hitherto.lint_path(clean_dir):
            return "lint_path returned findings on clean_dir"

        with open(os.path.join(clean_dir, "pkg", "bad.py"), "w", encoding="utf-8") as f:
            f.write(FINTA_STOCHRSI_LEAK)
        p_dir_bad = subprocess.run([sys.executable, "-m", "hitherto", "--lint", clean_dir],
                                   cwd=ROOT, capture_output=True, text=True)
        if p_dir_bad.returncode != 1 or "whole-series .min()" not in p_dir_bad.stderr:
            return "CLI leaky dir failed: rc=%d out=%r err=%r" % (p_dir_bad.returncode, p_dir_bad.stdout, p_dir_bad.stderr)
        if not hitherto.lint_path(clean_dir):
            return "lint_path missed nested leak in clean_dir"

        label_path = os.path.join(tmp, "labels.py")
        with open(label_path, "w", encoding="utf-8") as f:
            f.write('def f(df):\n    df["fwd_ret"] = df["close"].shift(-1)\n')
        p_lbl_default = subprocess.run([sys.executable, "-m", "hitherto", "--lint", label_path],
                                       cwd=ROOT, capture_output=True, text=True)
        if p_lbl_default.returncode != 1:
            return "CLI label default failed: rc=%d" % p_lbl_default.returncode
        for args in (["--lint", "--ignore-labels", label_path], ["--lint", label_path, "--ignore-labels"]):
            p_lbl_ign = subprocess.run([sys.executable, "-m", "hitherto"] + args,
                                       cwd=ROOT, capture_output=True, text=True)
            if p_lbl_ign.returncode != 0:
                return "CLI %r failed: rc=%d err=%r" % (args, p_lbl_ign.returncode, p_lbl_ign.stderr)

        # --format json and --format sarif
        p_json = subprocess.run([sys.executable, "-m", "hitherto", "--lint", "--format", "json", leak_path],
                                cwd=ROOT, capture_output=True, text=True)
        if p_json.returncode != 1:
            return "CLI --format json failed: rc=%d err=%r" % (p_json.returncode, p_json.stderr)
        parsed_json = json.loads(p_json.stdout)
        if parsed_json.get("tool") != "hitherto" or len(parsed_json.get("findings", [])) != 1:
            return "CLI --format json unexpected payload: %r" % (parsed_json,)

        p_sarif = subprocess.run([sys.executable, "-m", "hitherto", "--lint", "--format=sarif", leak_path],
                                 cwd=ROOT, capture_output=True, text=True)
        if p_sarif.returncode != 1:
            return "CLI --format=sarif failed: rc=%d err=%r" % (p_sarif.returncode, p_sarif.stderr)
        parsed_sarif = json.loads(p_sarif.stdout)
        if (
            parsed_sarif.get("version") != "2.1.0"
            or parsed_sarif["runs"][0]["results"][0]["ruleId"] != "HTO002"
        ):
            return "CLI --format=sarif unexpected payload: %r" % (parsed_sarif,)

        # Multi-path CLI (as invoked by pre-commit)
        p_multi_ok = subprocess.run([sys.executable, "-m", "hitherto", "--lint", clean_path, clean_path],
                                    cwd=ROOT, capture_output=True, text=True)
        if p_multi_ok.returncode != 0 or "scanned 2 Python files" not in p_multi_ok.stdout:
            return "CLI multi-path clean failed: rc=%d out=%r" % (p_multi_ok.returncode, p_multi_ok.stdout)
        p_multi_bad = subprocess.run([sys.executable, "-m", "hitherto", "--lint", clean_path, leak_path],
                                     cwd=ROOT, capture_output=True, text=True)
        if p_multi_bad.returncode != 1 or "whole-series .min()" not in p_multi_bad.stderr:
            return "CLI multi-path leaky failed: rc=%d err=%r" % (p_multi_bad.returncode, p_multi_bad.stderr)
    return None


# --- 4. Planted bugs in hitherto/lint.py ---

PLANTED_BUGS = [
    ("shift(-k) not flagged", "if k < 0:", "if k < -999999:"),
    ("shift(+k) repairs FUTURE", "if base.lag == FUTURE:\n        return LagVal(FUTURE, base.causes, base.kind)",
     "if base.lag == FUTURE:\n        return LagVal(0, (), \"series\")"),
    ("rolling(center=True) ignored", "if center is not None and _const_bool(center) is True:", "if False:"),
    ("whole-series methods ignored", "if method in WHOLE_SERIES_METHODS:", "if False:"),
    ("window exemption broken on rolling().min()", "if recv.kind == \"window\":\n                    return LagVal(recv.lag, recv.causes, \"series\")",
     "if False:\n                    return LagVal(recv.lag, recv.causes, \"series\")"),
    ("axis=1 exemption broken", "if recv.kind == \"scalar\" or _is_cross_sectional_axis(call):",
     "if recv.kind == \"scalar\":"),
    ("bfill not flagged", "if method in BACKFILL_METHODS:", "if False:"),
    ("fillna(method='bfill') not flagged", "if m_str in (\"bfill\", \"backfill\"):", "if False:"),
    ("diff(-k)/pct_change(-k) not flagged", "if method in (\"diff\", \"pct_change\"):", "if False:"),
    ("merge_asof forward not flagged", "if method == \"merge_asof\":", "if False:"),
    ("resample label='left' not flagged", "if label_str == \"left\":", "if False:"),
    ("fit_transform not flagged", "if method == \"fit_transform\":", "if False:"),
    ("numpy whole-series reductions not flagged", "and method in NUMPY_WHOLE_FUNCS", "and False"),
    ("DataFrame column propagation broken", "if col_key is not None and col_key in env:", "if False:"),
    ("bare helper interprocedural lookup disabled", "if func.id in self.functions:", "if False:"),
    ("class method interprocedural lookup disabled", "and (self._current_class, method) in self.methods", "and False"),
    ("in-place DataFrame helper column propagation disabled", "if isinstance(k, tuple) and k[0] in param_to_caller_var:", "if False:"),
    ("interprocedural repair helper return ignored", "if not returns:\n            return CLEAN", "if True:\n            return CLEAN"),
    ("summary reduction exemption broken", "return self.kind in (\"series\", \"window\") and (self.lag == FUTURE or self.lag > 0)", "return self.lag == FUTURE or self.lag > 0"),
    ("scalar math on np.sqrt treated as series", "and func.value.id in (\"np\", \"numpy\", \"math\")", "and False"),
    ("inline ignore on statement broken", "if self._node_ignored(node):", "if False:"),
    ("inline ignore on operation broken", "if call.lineno in self.ignored_lines:", "if False:"),
    ("ignore_labels option broken", "if self.ignore_labels and label_name is not None and _is_label_name(label_name):", "if False:"),
    ("polars join_asof forward not flagged", "if method == \"join_asof\":", "if False:"),
    ("polars fill_null backward not flagged", "if method == \"fill_null\":", "if False:"),
    ("polars with_columns tracking broken", "if method == \"with_columns\":", "if False:"),
    ("polars pl.col column lookup broken", "if cname is not None and (\"__pl_col__\", cname) in env:", "if False:"),
    ("train_test_split shuffle check broken", "if not is_chrono:", "if False:"),
    ("fit before train_test_split check broken", "if isinstance(arg, ast.Name) and (\"__fitted__\", arg.id) in env:", "if False:"),
    ("non-chronological splitter check broken", "if name in NON_CHRONO_SPLITTERS:", "if False:"),
    ("cross-file imported function tracing broken", "if func.id in self.imported_functions:", "if False:"),
    ("cross-file imported module tracing broken", "if isinstance(func.value, ast.Name) and func.value.id in self.imported_modules:", "if False:"),
    ("notebook .ipynb routing broken", "if path_str.endswith(\".ipynb\"):", "if False:"),
    ("notebook magic sanitization broken", "if stripped.startswith((\"%\", \"!\")):", "if False:"),
]


def run_notebook_check(lint_file_fn):
    with tempfile.TemporaryDirectory() as tmp:
        nb_path = os.path.join(tmp, "research.ipynb")
        nb = {
            "cells": [
                {"cell_type": "markdown", "source": ["# Quant Research\n"]},
                {
                    "cell_type": "code",
                    "source": [
                        "%matplotlib inline\n",
                        "!echo setup\n",
                        'df["a"] = df["close"].shift(-2)\n',
                        'df["fwd_ret"] = df["close"].shift(-1)\n',
                        "scaler.fit(X)\n",
                    ],
                },
                {
                    "cell_type": "code",
                    "source": [
                        "%%time\n",
                        'df["b"] = df["a"].shift(1)\n',
                        'df["sig"] = df["fwd_ret"] * 2\n',
                        "X_tr, X_te = train_test_split(X, y, shuffle=False)\n",
                    ],
                },
                {
                    "cell_type": "code",
                    "source": ['df["ok"] = df["close"].shift(-1)  # hitherto: ignore\n'],
                },
            ],
            "nbformat": 4,
            "nbformat_minor": 5,
        }
        with open(nb_path, "w", encoding="utf-8") as f:
            json.dump(nb, f)
        findings = lint_file_fn(nb_path)
        targets = [(os.path.basename(f.path), f.line, f.target) for f in findings]
        want = [
            ("research.ipynb#cell[1]", 3, "df['a']"),
            ("research.ipynb#cell[1]", 4, "df['fwd_ret']"),
            ("research.ipynb#cell[2]", 2, "df['b']"),
            ("research.ipynb#cell[2]", 3, "df['sig']"),
            ("research.ipynb#cell[2]", 4, "train_test_split(X, ...)"),
        ]
        if targets != want:
            return "notebook check expected %r, got %r" % (want, targets)
        if "research.ipynb#cell[1]:3:" not in findings[2].format():
            return "cross-cell cause not formatted cleanly: %r" % (findings[2].format(),)
        # ignore_labels=True skips df['fwd_ret'] in cell[1] but still flags df['sig'] in cell[2]
        ign = lint_file_fn(nb_path, ignore_labels=True)
        ign_targets = [f.target for f in ign]
        if "df['fwd_ret']" in ign_targets or "df['sig']" not in ign_targets:
            return "notebook ignore_labels failed: %r" % (ign_targets,)
    return None


def run_cross_file_check(lint_file_fn):
    with tempfile.TemporaryDirectory() as tmp:
        pkg = os.path.join(tmp, "pkg")
        os.makedirs(pkg)
        with open(os.path.join(pkg, "__init__.py"), "w", encoding="utf-8") as f:
            f.write("")
        with open(os.path.join(pkg, "helpers.py"), "w", encoding="utf-8") as f:
            f.write(
                "def leaky_scale(s):\n"
                "    return (s - s.min()) / (s.max() - s.min())\n"
                "def delay2(s):\n"
                "    return s.shift(2)\n"
                "def add_bad_col(frame):\n"
                '    frame["a"] = frame["close"].shift(-2)\n'
            )
        caller = os.path.join(pkg, "caller.py")
        with open(caller, "w", encoding="utf-8") as f:
            f.write(
                "from .helpers import leaky_scale, delay2\n"
                "from . import helpers as h\n"
                "def run_strat(df):\n"
                '    df["z1"] = leaky_scale(df["rsi"])\n'
                '    df["z2"] = h.leaky_scale(df["rsi"])\n'
                '    a = df["close"].shift(-2)\n'
                '    df["ok"] = delay2(a)\n'
                "    h.add_bad_col(df)\n"
                '    df["b"] = df["a"].shift(1)\n'
            )
        findings = lint_file_fn(caller)
        targets = [(f.target, f.lag) for f in findings]
        want = [("df['z1']", "future"), ("df['z2']", "future"), ("df['b']", 1)]
        if targets != want:
            return "cross-file check expected %r, got %r" % (want, targets)
        if not any("helpers.py" in f.format() for f in findings):
            return "cross-file finding should cite helpers.py: %r" % (findings[0].format(),)
    return None


def run_planted_bugs():
    lint_path = os.path.join(ROOT, "hitherto", "linter.py")
    with open(lint_path, encoding="utf-8") as f:
        original = f.read()
    for desc, old, new in PLANTED_BUGS:
        count = original.count(old)
        if count != 1:
            return "planted bug %r matched %d times in hitherto/lint.py (must match once)" % (desc, count)
        mutated = original.replace(old, new, 1)
        ns = {"__package__": "hitherto", "__name__": "hitherto.linter"}
        exec(compile(mutated, "<mutated lint.py>", "exec"), ns)
        try:
            err = (
                run_unit_cases(ns["lint"])
                or run_cross_file_check(ns["lint_file"])
                or run_notebook_check(ns["lint_file"])
            )
        except SyntaxError as exc:
            err = str(exc)
        if err is None:
            return "MISSED planted bug: %s" % desc
    return None


def main():
    err = run_unit_cases(hitherto.lint)
    if err:
        print("UNIT CHECK FAILED:", err)
        return 1
    err = run_cross_file_check(hitherto.lint_file)
    if err:
        print("CROSS-FILE CHECK FAILED:", err)
        return 1
    err = run_notebook_check(hitherto.lint_file)
    if err:
        print("NOTEBOOK CHECK FAILED:", err)
        return 1
    err = run_dynamic_crosscheck(hitherto.lint)
    if err:
        print("DYNAMIC CROSS-CHECK FAILED:", err)
        return 1
    err = run_cli_check()
    if err:
        print("CLI CHECK FAILED:", err)
        return 1
    err = run_planted_bugs()
    if err:
        print("PLANTED BUG CHECK FAILED:", err)
        return 1
    print(
        "hitherto.lint verified: %d leaky cases caught, %d honest cases clean, "
        "cross-file & notebook tracing passed, %d dynamic changed-future pipelines matched static verdicts, "
        "CLI passed, %d of %d planted bugs caught"
        % (len(MUST_CATCH), len(MUST_ALLOW), len(DYNAMIC_PIPELINES), len(PLANTED_BUGS), len(PLANTED_BUGS))
    )
    return 0


if __name__ == "__main__":
    sys.exit(main())
