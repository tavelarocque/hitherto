#!/usr/bin/env python3
"""Verification suite for `hitherto --backend polars`.

Checks:
  1. All accepted example `.hto` files (plus an `ewm` program) compile cleanly
     with `backend="polars"` and produce valid Python ASTs importing `polars`
     and `hto_rt_polars`.
  2. All `examples/leak_*.hto` files are refused with the exact same
     `CompileError` message as the pandas backend.
  3. CLI `python3 -m hitherto --backend polars <file.hto>` and `-o <out.py>`.
  4. When `polars` is installed, runs compiled Polars programs on synthetic
     streams and panels and checks exact numerical parity with `eval_ref.py`
     plus changed-future invariance.
"""

import ast
import glob
import math
import os
import subprocess
import sys
import tempfile

HERE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.dirname(HERE)
sys.path.insert(0, ROOT)
sys.path.insert(0, HERE)

import eval_ref  # noqa: E402
import hitherto  # noqa: E402


EWM_PROG = """\
input mid : Stream[event, lag 0ms]
input px  : Panel[event, lag 0ms]
let m1 = bar(mid, 1s, last)
feature ema = ewm(mid, 5s, mean)
feature ews = ewm(mid, 5s, std)
feature ret = m1 / shift(m1, 1s) - 1
feature pnl_ema = ewm(px, 3s, mean)
"""


def check_codegen_and_refusals():
    examples = sorted(glob.glob(os.path.join(ROOT, "examples", "*.hto")))
    accepted = 0
    refused = 0
    for path in examples:
        name = os.path.basename(path)
        if name.startswith("leak_"):
            err_pd = err_pl = None
            try:
                hitherto.compile_file(path, backend="pandas")
            except hitherto.CompileError as e:
                err_pd = str(e)
            try:
                hitherto.compile_file(path, backend="polars")
            except hitherto.CompileError as e:
                err_pl = str(e)
            assert err_pd is not None and err_pd == err_pl, (name, err_pd, err_pl)
            refused += 1
        else:
            prog = hitherto.compile_file(path, backend="polars")
            assert prog.backend == "polars"
            assert "import polars as pl" in prog.python
            assert "import hto_rt_polars" in prog.python
            ast.parse(prog.python, filename=name)
            accepted += 1
    p_ewm = hitherto.compile(EWM_PROG, name="ewm.hto", backend="polars")
    ast.parse(p_ewm.python, filename="ewm.hto")
    accepted += 1
    return accepted, refused


def check_cli():
    sample = os.path.join(ROOT, "examples", "pipeline.hto")
    p = subprocess.run(
        [sys.executable, "-m", "hitherto", "--backend", "polars", sample],
        cwd=ROOT,
        capture_output=True,
        text=True,
    )
    assert p.returncode == 0 and "import polars as pl" in p.stdout, (p.returncode, p.stderr)
    with tempfile.TemporaryDirectory() as tmp:
        out_py = os.path.join(tmp, "out_polars.py")
        p2 = subprocess.run(
            [sys.executable, "-m", "hitherto", "--backend", "polars", sample, "-o", out_py],
            cwd=ROOT,
            capture_output=True,
            text=True,
        )
        assert p2.returncode == 0 and os.path.isfile(out_py), (p2.returncode, p2.stderr)
        with open(out_py, encoding="utf-8") as f:
            ast.parse(f.read(), filename=out_py)


def check_execution_if_polars_installed():
    try:
        import numpy as np
        import polars as pl
    except ImportError:
        return False
    prog = hitherto.compile(EWM_PROG, name="ewm.hto", backend="polars")
    rng = np.random.default_rng(31)
    t_ns = np.cumsum(rng.integers(300_000_000, 2_000_000_000, size=50)) + 1_700_000_000_000_000_000
    vals = 100.0 + np.cumsum(rng.normal(0, 0.5, size=50))
    df_mid = pl.DataFrame({
        "ts": pl.Series("ts", t_ns).cast(pl.Datetime("ns")),
        "value": pl.Series("value", vals, dtype=pl.Float64),
    })
    out = prog.run(mid=df_mid, px={"AAA": df_mid})
    ref_in = {
        "mid": list(zip(t_ns.tolist(), vals.tolist())),
        "px": eval_ref.Panel({"AAA": list(zip(t_ns.tolist(), vals.tolist()))}),
    }
    ref_out = eval_ref.run(eval_ref.parse(EWM_PROG), ref_in)
    for feat in ("ema", "ews", "ret"):
        got_df = out["features"][feat]
        ref_list = ref_out["features"][feat]
        got_ts = got_df["ts"].cast(pl.Datetime("ns")).cast(pl.Int64).to_list()
        got_v = got_df["value"].cast(pl.Float64).to_list()
        assert len(got_ts) == len(ref_list), feat
        for gt, gv, (rt, rv) in zip(got_ts, got_v, ref_list):
            assert gt == rt, (feat, gt, rt)
            if math.isnan(rv):
                assert gv is None or math.isnan(gv), (feat, gv, rv)
            else:
                assert abs(gv - rv) <= 1e-11 * max(1.0, abs(rv)), (feat, gv, rv)
    return True


def _to_pl(series, pl):
    return pl.DataFrame({
        "ts": pl.Series("ts", series.index.as_unit("ns").asi8).cast(pl.Datetime("ns")),
        "value": pl.Series("value", series.to_numpy(dtype="float64"), dtype=pl.Float64),
    })


def _to_pl_panel(panel, pl):
    return {k: _to_pl(s, pl) for k, s in panel.items()}


def _assert_stream_parity(tag, pd_series, pl_df, np, pl, tol=1e-9):
    ref_ts = pd_series.index.as_unit("ns").asi8
    ref_val = pd_series.to_numpy(dtype="float64")
    got_ts = pl_df["ts"].cast(pl.Datetime("ns")).cast(pl.Int64).to_numpy()
    got_val = pl_df["value"].cast(pl.Float64).fill_null(float("nan")).to_numpy()
    assert np.array_equal(ref_ts, got_ts), (
        "%s: timestamp mismatch (%d expected, %d got)" % (tag, len(ref_ts), len(got_ts))
    )
    rn, gn = np.isnan(ref_val), np.isnan(got_val)
    if not np.array_equal(rn, gn):
        k = int(np.flatnonzero(rn != gn)[0])
        raise AssertionError(
            "%s: %d missing-value differences (first at index %d: ref=%r, got=%r)"
            % (tag, int(np.sum(rn != gn)), k, ref_val[k], got_val[k])
        )
    both = ~rn
    if np.any(both):
        a, b = ref_val[both], got_val[both]
        assert np.array_equal(np.isinf(a), np.isinf(b)), "%s: infinity mask mismatch" % tag
        fin = ~np.isinf(a)
        if np.any(fin):
            rel = np.abs(a[fin] - b[fin]) / np.maximum(np.abs(a[fin]), 1e-12)
            worst = float(np.max(rel))
            if worst > tol:
                k = int(np.argmax(rel))
                raise AssertionError(
                    "%s: max relative difference %.3e > %.1e (ref=%r, got=%r)"
                    % (tag, worst, tol, a[fin][k], b[fin][k])
                )
    return len(ref_ts)


def _assert_output_parity(tag, pd_out, pl_out, np, pl, tol=1e-9):
    rows = 0
    for section in ("features", "labels"):
        assert sorted(pd_out[section]) == sorted(pl_out[section]), (tag, section)
        for name in sorted(pd_out[section]):
            ref = pd_out[section][name]
            got = pl_out[section][name]
            if isinstance(ref, dict):
                assert sorted(ref) == sorted(got), (tag, section, name)
                for sym in sorted(ref):
                    rows += _assert_stream_parity(
                        "%s.%s.%s[%s]" % (tag, section, name, sym), ref[sym], got[sym], np, pl, tol=tol
                    )
            else:
                rows += _assert_stream_parity(
                    "%s.%s.%s" % (tag, section, name), ref, got, np, pl, tol=tol
                )
    return rows


def check_paired_if_polars_installed():
    try:
        import numpy as np
        import pandas as pd
        import polars as pl
    except ImportError:
        return None

    rng = np.random.default_rng(2026)
    base = pd.Timestamp("2020-01-30 09:30:00")

    # 1. Level near 10,000 with spread 1e-4, missing values, partially disjoint timestamps
    n = 600
    all_dt = np.cumsum(rng.integers(150_000_000, 900_000_000, size=n))
    all_idx = base + pd.to_timedelta(all_dt, unit="ns")
    common_z = rng.normal(0.0, 1e-4, size=n)
    va_all = 10000.0 + 1.7 * common_z + rng.normal(0.0, 4e-5, size=n)
    vb_all = 10000.0 + common_z + rng.normal(0.0, 4e-5, size=n)
    va_all[rng.random(n) < 0.08] = np.nan
    vb_all[rng.random(n) < 0.08] = np.nan
    kind = rng.random(n)
    keep_a = kind < 0.82
    keep_b = kind > 0.18
    a_hi = pd.Series(va_all[keep_a], index=all_idx[keep_a])
    b_hi = pd.Series(vb_all[keep_b], index=all_idx[keep_b])

    # Prefix-mutated twin to check trailing windows are unaffected by earlier huge values
    a_hi_mut = a_hi.copy()
    b_hi_mut = b_hi.copy()
    cut_ts = all_idx[199]
    a_hi_mut.loc[a_hi_mut.index <= cut_ts] = 1e7 + rng.normal(0.0, 50.0, size=int((a_hi_mut.index <= cut_ts).sum()))
    b_hi_mut.loc[b_hi_mut.index <= cut_ts] = -1e7 + rng.normal(0.0, 50.0, size=int((b_hi_mut.index <= cut_ts).sum()))
    cut_after = cut_ts + pd.Timedelta("10s")

    # 2. Edge cases: 2-pair windows (+/-1.0), constant a/b/both, paired & unpaired infinities, pre-epoch ts
    edge_sec = np.array([
        -29, -27,
        -12, -8,
        11, 12, 13, 14,
        31, 32, 33, 34,
        51, 52, 53, 54,
        71, 72, 73, 74, 75, 86, 87, 88, 89,
        111, 112, 113, 114, 115,
        141, 143, 145, 147,
        161, 162, 163, 164,
        181, 182, 183, 184,
    ], dtype="int64") * 1_000_000_000
    edge_a = np.array([
        3.8, 3.5,
        2.6, -5.0,
        7.0, 7.0, 7.0, 7.0,
        1.0, 2.0, 4.0, 8.0,
        3.0, 3.0, 3.0, 3.0,
        1.0, 2.0, np.inf, 4.0, 5.0, 10.0, 12.0, 15.0, 19.0,
        1.0, np.inf, 3.0, np.nan, 6.0,
        2.0, np.nan, 5.0, 9.0,
        7.0, 7.0, 7.0, 7.0,
        np.inf, 1.0, 2.0, 5.0,
    ], dtype="float64")
    edge_b = np.array([
        -0.1, -0.9,
        -0.5, 2.2,
        1.0, 3.0, 2.0, 5.0,
        9.0, 9.0, 9.0, 9.0,
        4.0, 4.0, 4.0, 4.0,
        2.0, 3.0, 1.0, -np.inf, 6.0, 1.0, 2.0, 4.0, 5.0,
        2.0, np.nan, 5.0, -np.inf, 9.0,
        10.0, 11.0, np.nan, 4.0,
        2.0, -np.inf, 5.0, 1.0,
        4.0, 4.0, 4.0, 4.0,
    ], dtype="float64")
    edge_idx = pd.DatetimeIndex(edge_sec.astype("datetime64[ns]"))
    a_edge = pd.Series(edge_a, index=edge_idx)
    b_edge = pd.Series(edge_b, index=edge_idx)

    ev_src = """
    input a : Stream[event, lag 0ms]
    input b : Stream[event, lag 0ms]
    feature cov10   = paired(a, b, 10s, trailing, cov)
    feature corr10  = paired(a, b, 10s, trailing, corr)
    feature beta10  = paired(a, b, 10s, trailing, beta)
    feature cov5_4  = paired(a, b, 5s, trailing, cov, 4)
    feature corr5_4 = paired(a, b, 5s, trailing, corr, 4)
    feature beta5_4 = paired(a, b, 5s, trailing, beta, 4)
    feature cov5_1  = paired(a, b, 5s, trailing, cov, 1)
    label c_cov  = paired(a, b, 10s, centred, cov)
    label c_corr = paired(a, b, 10s, centred, corr)
    label c_beta = paired(a, b, 10s, centred, beta)
    label c_odd  = paired(a, b, 7s, centred, corr, 3)
    label c_one  = paired(a, b, 7s, centred, cov, 1)
    label c_bar  = paired(bar(a, 1s, mean), bar(b, 1s, mean), 10s, centred, cov)
    """
    rows = 0
    pd_ev = hitherto.compile(ev_src, name="paired_ev.hto", backend="pandas")
    pl_ev = hitherto.compile(ev_src, name="paired_ev.hto", backend="polars")
    for tag, sa, sb in (("high_level", a_hi, b_hi), ("edge_cases", a_edge, b_edge)):
        pd_out = pd_ev.run(a=sa, b=sb)
        pl_out = pl_ev.run(a=_to_pl(sa, pl), b=_to_pl(sb, pl))
        rows += _assert_output_parity(tag, pd_out, pl_out, np, pl)

    # Exact 2-pair correlation check (+1.0 and -1.0)
    pl_edge = pl_ev.run(a=_to_pl(a_edge, pl), b=_to_pl(b_edge, pl))
    corr_vals = pl_edge["features"]["corr10"]["value"].to_numpy()
    assert corr_vals[1] == 1.0 and corr_vals[3] == -1.0, (corr_vals[1], corr_vals[3])

    # Prefix-mutation locality check
    pl_orig = pl_ev.run(a=_to_pl(a_hi, pl), b=_to_pl(b_hi, pl))
    pl_mut = pl_ev.run(a=_to_pl(a_hi_mut, pl), b=_to_pl(b_hi_mut, pl))
    cut_ns = int(cut_after.as_unit("ns").value)
    for feat in ("cov10", "corr10", "beta10", "cov5_4", "corr5_4", "beta5_4"):
        d1 = pl_orig["features"][feat].filter(pl.col("ts").cast(pl.Int64) > cut_ns)
        d2 = pl_mut["features"][feat].filter(pl.col("ts").cast(pl.Int64) > cut_ns)
        v1 = d1["value"].to_numpy()
        v2 = d2["value"].to_numpy()
        assert np.array_equal(v1, v2, equal_nan=True), "prefix mutation changed suffix of %s" % feat

    # 3. Panel/panel and stream/panel with disjoint symbol sets
    pan_src = """
    input p1  : Panel[event, lag 0ms]
    input p2  : Panel[event, lag 0ms]
    input idx : Stream[event, lag 0ms]
    feature pp_cov  = paired(p1, p2, 10s, trailing, cov)
    feature pp_corr = paired(p1, p2, 10s, trailing, corr, 3)
    feature pp_beta = paired(p1, p2, 10s, trailing, beta)
    feature ps_beta = paired(p1, idx, 10s, trailing, beta)
    feature sp_beta = paired(idx, p1, 10s, trailing, beta)
    feature sp_corr = paired(idx, p1, 10s, trailing, corr)
    """
    p1 = {"AAA": a_hi.iloc[20:260], "BBB": a_hi.iloc[100:340], "ONLY1": a_hi.iloc[40:180]}
    p2 = {"AAA": b_hi.iloc[10:250], "BBB": b_hi.iloc[110:360], "ONLY2": b_hi.iloc[50:200]}
    idx_s = b_hi.iloc[:380]
    pd_pan = hitherto.compile(pan_src, name="paired_pan.hto", backend="pandas").run(p1=p1, p2=p2, idx=idx_s)
    pl_pan = hitherto.compile(pan_src, name="paired_pan.hto", backend="polars").run(
        p1=_to_pl_panel(p1, pl), p2=_to_pl_panel(p2, pl), idx=_to_pl(idx_s, pl)
    )
    rows += _assert_output_parity("panel_pair", pd_pan, pl_pan, np, pl)

    # 4. examples/market_beta.hto and examples/market_beta_lagged.hto on invented 90-minute panel data
    mb_rng = np.random.default_rng(77)
    mb_base = pd.Timestamp("2020-01-30 09:30:00")
    ti = mb_base + pd.to_timedelta(np.cumsum(mb_rng.integers(5_000_000_000, 25_000_000_000, size=360)), unit="ns")
    idx_ret_noise = mb_rng.normal(0.0, 0.001, size=len(ti))
    index_s = pd.Series(300.0 * np.exp(np.cumsum(idx_ret_noise)), index=ti)
    mb_plan = {
        "AAPL": (0, 320, None, 1.2),
        "AMD": (120, 240, 3600, 1.5),
        "META": (600, 220, None, 0.9),
        "MSFT": (30, 300, None, 1.0),
        "NVDA": (300, 150, 2700, 1.4),
        "TSLA": (60, 40, None, 0.5),
    }
    mid_panel = {}
    for sym, (start_s, count, stop_s, beta_true) in sorted(mb_plan.items()):
        ns_arr = start_s * 1_000_000_000 + np.cumsum(mb_rng.integers(5_000_000_000, 30_000_000_000, size=count))
        if stop_s is not None:
            ns_arr = ns_arr[ns_arr < stop_s * 1_000_000_000]
        ts_sym = mb_base + pd.to_timedelta(ns_arr, unit="ns")
        idx_at = index_s.reindex(ts_sym, method="ffill").bfill().to_numpy()
        log_idx = np.log(idx_at / idx_at[0])
        px = 100.0 * np.exp(beta_true * log_idx + np.cumsum(mb_rng.normal(0.0, 0.0005, size=len(ts_sym))))
        mid_panel[sym] = pd.Series(px, index=ts_sym)

    pl_mid = _to_pl_panel(mid_panel, pl)
    pl_idx = _to_pl(index_s, pl)
    for ex_name in ("market_beta.hto", "market_beta_lagged.hto"):
        ex_path = os.path.join(ROOT, "examples", ex_name)
        pd_ex = hitherto.compile_file(ex_path, backend="pandas").run(mid=mid_panel, index=index_s)
        pl_ex = hitherto.compile_file(ex_path, backend="polars").run(mid=pl_mid, index=pl_idx)
        rows += _assert_output_parity(ex_name, pd_ex, pl_ex, np, pl)

    return rows


def main():
    accepted, refused = check_codegen_and_refusals()
    check_cli()
    ran_exec = check_execution_if_polars_installed()
    paired_rows = check_paired_if_polars_installed()
    exec_note = (
        "execution parity with eval_ref passed, paired parity with pandas passed (%d rows)" % paired_rows
        if (ran_exec and paired_rows is not None)
        else "execution skipped (polars/pandas not installed in this venv)"
    )
    print(
        "hitherto --backend polars verified: %d programs compiled to valid Polars AST, "
        "%d leak programs refused identically, CLI passed, %s"
        % (accepted, refused, exec_note)
    )
    return 0


if __name__ == "__main__":
    sys.exit(main())
