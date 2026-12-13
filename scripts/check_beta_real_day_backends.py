#!/usr/bin/env python3
"""Run examples/market_beta.hto and examples/market_beta_lagged.hto on the
real 200-stock day (2020-01-30) through Polars and through OCaml Incremental,
and compare every feature row with pandas: the same timestamps, the same
missing values, and values within 1e-9 relative. Prints the largest relative
difference and, for Polars, the best of three runs against pandas.

OCaml replays every row of the day tick by tick, built with
scripts/check_ocaml_panels.py's project, and is skipped with a message when
dune cannot build it (it needs core and incremental).

Needs the panel exported by scripts/export_panel.py (demo/data/panels, which
git ignores). Exit code 0 when everything matches, 1 when anything differs,
2 when the panel is not there."""

import os
import shutil
import subprocess
import sys
import tempfile
import time

import numpy as np

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT)
sys.path.insert(0, os.path.join(ROOT, "runtime"))
sys.path.insert(0, os.path.join(ROOT, "scripts"))

import hitherto  # noqa: E402
import check_ocaml_panels  # noqa: E402
from bench_market_beta_real_day import DATA, load  # noqa: E402

PROGRAMS = (
    ("market_beta.hto", check_ocaml_panels.BETA_FEATURES, "beta_out.bin"),
    ("market_beta_lagged.hto", check_ocaml_panels.BETA_LAG_FEATURES, "beta_lag_out.bin"),
)
TOL = 1e-9


def tally(pairs):
    """pairs: (ref_ts, ref_val, got_ts, got_val). Returns rows, non-missing,
    missing-value differences, largest relative difference, timestamp problems."""
    rows = nonnan = nand = bad_ts = 0
    worst = 0.0
    for rts, x, gts, y in pairs:
        if not np.array_equal(rts, gts):
            bad_ts += 1
            continue
        rows += len(x)
        nand += int(np.sum(np.isnan(x) != np.isnan(y)))
        ok = ~np.isnan(x) & ~np.isnan(y)
        nonnan += int(ok.sum())
        if ok.any():
            worst = max(worst, float(np.max(np.abs(x[ok] - y[ok]) / np.maximum(np.abs(x[ok]), 1e-12))))
    return rows, nonnan, nand, worst, bad_ts


def report(tag, rows, nonnan, nand, worst, bad_ts):
    print(f"{tag}: {rows:,} feature rows, {nonnan:,} non-missing, {nand} missing-value differences, "
          f"{bad_ts} timestamp differences, max relative difference {worst:.3e}")
    return nand == 0 and bad_ts == 0 and worst <= TOL


def run_polars(mid, index, expected):
    import polars as pl

    def to_pl(s):
        return pl.DataFrame({
            "ts": pl.Series("ts", s.index.as_unit("ns").asi8).cast(pl.Datetime("ns")),
            "value": pl.Series("value", s.to_numpy(dtype="float64"), dtype=pl.Float64),
        })

    pmid = {k: to_pl(s) for k, s in mid.items()}
    pidx = to_pl(index)
    good = True
    for prog, feats, _ in PROGRAMS:
        compiled = hitherto.compile_file(os.path.join(ROOT, "examples", prog), backend="polars")
        times = []
        for _ in range(3):
            t0 = time.perf_counter()
            got = compiled.run(mid=pmid, index=pidx)["features"]
            times.append(time.perf_counter() - t0)
        ref, ref_times = expected[prog]
        pairs = []
        for name in feats:
            if sorted(ref[name]) != sorted(got[name]):
                print(f"polars {prog} {name}: the symbols differ")
                good = False
                continue
            for sym, s in ref[name].items():
                g = got[name][sym]
                pairs.append((
                    s.index.as_unit("ns").asi8,
                    s.to_numpy(dtype="float64"),
                    g["ts"].cast(pl.Datetime("ns")).cast(pl.Int64).to_numpy(),
                    g["value"].cast(pl.Float64).fill_null(float("nan")).to_numpy(),
                ))
        good &= report(f"polars {prog}", *tally(pairs))
        print(f"polars {prog}: best of three {min(times):.2f} s, pandas {min(ref_times):.2f} s")
    return good


def run_ocaml(mid, index, expected):
    with tempfile.TemporaryDirectory(prefix="hto-ocaml-real-") as tmp:
        invented = check_ocaml_panels.invented_beta_panel
        check_ocaml_panels.invented_beta_panel = lambda: (mid, index)
        try:
            check_ocaml_panels.prepare(tmp)
        finally:
            check_ocaml_panels.invented_beta_panel = invented
        built = False
        for cmd in (["dune", "build", "--profile", "release"],
                    ["opam", "exec", "--switch=default", "--", "dune", "build", "--profile", "release"]):
            try:
                if subprocess.run(cmd, cwd=tmp, capture_output=True, text=True).returncode == 0:
                    built = True
                    break
            except FileNotFoundError:
                continue
        if not built:
            print("ocaml: skipped, dune could not build the project (it needs core and incremental)")
            return True
        subprocess.run([os.path.join(tmp, "_build", "default", "panel_main.exe"), tmp],
                       cwd=tmp, check=True, capture_output=True)
        good = True
        for prog, feats, out in PROGRAMS:
            ref = expected[prog][0]
            got = check_ocaml_panels.read_out(os.path.join(tmp, out), feats)
            pairs = []
            for name in feats:
                if sorted(ref[name]) != sorted(got[name]):
                    print(f"ocaml {prog} {name}: the symbols differ")
                    good = False
                    continue
                for sym, s in ref[name].items():
                    g = got[name][sym]
                    pairs.append((
                        s.index.as_unit("ns").asi8,
                        s.to_numpy(dtype="float64"),
                        np.array([t for t, _ in g], dtype="int64"),
                        np.array([v for _, v in g], dtype="float64"),
                    ))
            good &= report(f"ocaml {prog}", *tally(pairs))
        return good


def main():
    """Check 2020-01-30, or the days named (YYYY-MM-DD), or `all` exported days."""
    panels = os.path.dirname(DATA)
    days = sys.argv[1:] or [os.path.basename(DATA)]
    if days == ["all"]:
        days = sorted(d for d in os.listdir(panels) if os.path.exists(os.path.join(panels, d, "mid.parquet")))
    for day in days:
        rc = check_day(day, os.path.join(panels, day))
        if rc != 0:
            return rc
    return 0


def check_day(day, data):
    if not os.path.exists(os.path.join(data, "mid.parquet")):
        print(f"the panel for {day} is not in demo/data/panels: run scripts/export_panel.py first")
        return 2
    mid, index = load(data)
    print(f"{day}: {len(mid)} symbols, {sum(len(s) for s in mid.values()) + len(index):,} input rows")
    expected = {}
    for prog, _, _ in PROGRAMS:
        compiled = hitherto.compile_file(os.path.join(ROOT, "examples", prog), backend="pandas")
        times = []
        for _ in range(3):
            t0 = time.perf_counter()
            out = compiled.run(mid=mid, index=index)["features"]
            times.append(time.perf_counter() - t0)
        expected[prog] = (out, times)
    good = True
    try:
        import polars  # noqa: F401
    except ImportError:
        print("polars: skipped, it is not installed")
    else:
        good &= run_polars(mid, index, expected)
    if shutil.which("dune") or shutil.which("opam"):
        good &= run_ocaml(mid, index, expected)
    else:
        print("ocaml: skipped, neither dune nor opam is on the PATH")
    print("ALL MATCH" if good else "DIFFERENCES FROM PANDAS")
    return 0 if good else 1


if __name__ == "__main__":
    sys.exit(main())
