#!/usr/bin/env python3
"""Verify the optimizing SSA DAG IR (`--ir`) and compiled Rust backend (`--backend rust`)."""

import glob
import os
import shutil
import struct
import subprocess
import sys
import tempfile

import numpy as np
import pandas as pd

HERE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.dirname(HERE)
sys.path.insert(0, ROOT)
sys.path.insert(0, os.path.join(ROOT, "runtime"))

import hitherto  # noqa: E402
from hitherto import ir  # noqa: E402


def find_rustc():
    path = shutil.which("rustc")
    if path:
        return path
    cand = os.path.expanduser("~/.cargo/bin/rustc")
    if os.path.exists(cand):
        return cand
    raise RuntimeError("No rustc compiler found")


def write_stream_bin(f, s):
    ts = s.index.as_unit("ns").asi8.astype("<i8", copy=False)
    val = s.to_numpy(dtype="<f8", copy=False)
    f.write(struct.pack("<Q", len(ts)))
    f.write(ts.tobytes())
    f.write(val.tobytes())


def read_stream_bin(f):
    (n,) = struct.unpack("<Q", f.read(8))
    ts = np.frombuffer(f.read(n * 8), dtype="<i8").copy()
    val = np.frombuffer(f.read(n * 8), dtype="<f8").copy()
    return ts, val


def write_panel_bin(f, p):
    keys = sorted(p.keys())
    f.write(struct.pack("<I", len(keys)))
    for k in keys:
        kb = k.encode("utf-8")
        f.write(struct.pack("<I", len(kb)))
        f.write(kb)
        write_stream_bin(f, p[k])


def read_panel_bin(f):
    (n_syms,) = struct.unpack("<I", f.read(4))
    out = {}
    for _ in range(n_syms):
        (slen,) = struct.unpack("<I", f.read(4))
        sym = f.read(slen).decode("utf-8")
        out[sym] = read_stream_bin(f)
    return out


def assert_series_bit_identical(label, ps, rts, rval):
    pts = ps.index.as_unit("ns").asi8
    pval = ps.to_numpy(dtype="float64", copy=False)
    assert np.array_equal(pts, rts), f"{label}: ts mismatch (pandas={len(pts)}, rust={len(rts)})"
    pnan = np.isnan(pval)
    rnan = np.isnan(rval)
    nd = int(np.sum(pnan != rnan))
    assert nd == 0, f"{label}: {nd} NaN mismatches"
    ok = ~pnan
    if np.any(ok):
        pv, rv = pval[ok], rval[ok]
        pbits = pv.view(np.uint64)
        rbits = rv.view(np.uint64)
        if not np.array_equal(pbits, rbits):
            bad = np.flatnonzero(pbits != rbits)
            i = int(bad[0])
            raise AssertionError(
                f"{label}: {len(bad)} bit mismatches; first non-NaN idx={i}: "
                f"pandas={pv[i]!r} (0x{int(pbits[i]):016x}) vs rust={rv[i]!r} (0x{int(rbits[i]):016x})"
            )


def assert_series_parity(label, ps, rts, rval, tol=1e-12):
    pts = ps.index.as_unit("ns").asi8
    pval = ps.to_numpy(dtype="float64", copy=False)
    assert np.array_equal(pts, rts), f"{label}: ts mismatch (pandas={len(pts)}, rust={len(rts)})"
    pnan = np.isnan(pval)
    rnan = np.isnan(rval)
    nd = int(np.sum(pnan != rnan))
    assert nd == 0, f"{label}: {nd} NaN mismatches"
    ok = ~pnan
    if np.any(ok):
        pv, rv = pval[ok], rval[ok]
        assert np.array_equal(np.isinf(pv), np.isinf(rv)), f"{label}: inf mismatch"
        fin = ~np.isinf(pv)
        if np.any(fin):
            diff = np.abs(pv[fin] - rv[fin])
            rel = diff / np.maximum(np.abs(pv[fin]), 1e-12)
            max_rel = float(np.max(rel))
            assert max_rel <= tol, f"{label}: max_rel={max_rel:.3e} > {tol:.1e}"


def check_ir_optimizations():
    src = """
    fn ret(s, w) = s / shift(s, w) - 1
    input px : Stream[bar 1s, lag 0ms]
    # Duplicate subexpressions (CSE), algebraic identities (folding), shift fusion, and dead let (DCE)
    let r1 = ret(px, 1s)
    let r2 = ret(px, 1s)
    let fused = shift(shift(px, 1s), 2s)
    let cancel = shift(lead(px, 3s), 3s)
    let dead_val = rolling(px, 5s, trailing, mean)
    feature out = (r1 + r2) * (1 * 1) + (fused - fused) + (cancel + 0)
    """
    ir_prog = ir.compile_ir(src, "opt.hto")
    st = ir_prog.stats
    assert st["folded"] >= 4, "expected constant/algebraic/shift folding, got %r" % st
    assert st["cse"] >= 2, "expected CSE deduplication of duplicate ret() calls, got %r" % st
    assert st["dce"] >= 1, "expected DCE of dead_val, got %r" % st
    text = ir_prog.format_text()
    assert "; passes:" in text and "features: out=" in text


def check_rust_codegen_and_cli():
    # All 6 leak programs must be refused identically before Rust codegen
    for path in sorted(glob.glob(os.path.join(ROOT, "examples", "leak_*.hto"))):
        try:
            hitherto.compile_file(path, backend="rust")
            raise AssertionError("expected CompileError on %s" % path)
        except hitherto.CompileError as e_rs:
            try:
                hitherto.compile_file(path, backend="pandas")
            except hitherto.CompileError as e_pd:
                assert str(e_rs) == str(e_pd), (str(e_rs), str(e_pd))

    # All accepted pipelines (single-stock + many_stocks panel/universe + market_beta) + Bitemporal compile cleanly to Rust
    for name in ("pipeline.hto", "pipeline_carry.hto", "pipeline_fill.hto", "pipeline_enough.hto", "many_stocks.hto", "market_beta.hto"):
        path = os.path.join(ROOT, "examples", name)
        prog = hitherto.compile_file(path, backend="rust")
        assert "pub fn run(" in prog.python and "pub struct Output" in prog.python
        assert "mod hto_rt;" in prog.python

    bt_src = """
    input px  : Stream[bar 1min, lag 0ms]
    input gdp : Bitemporal[event]
    feature pit   = as_of(px, gdp)
    label   final = latest_revision(gdp)
    """
    bt_prog = hitherto.compile(bt_src, name="macro.hto", backend="rust")
    assert "hto_rt::as_of" in bt_prog.python and "hto_rt::latest_revision" in bt_prog.python

    # CLI --ir and --backend rust
    p_ir = subprocess.run(
        [sys.executable, "-m", "hitherto", "--ir", os.path.join(ROOT, "examples", "many_stocks.hto")],
        capture_output=True,
        text=True,
        env=dict(os.environ, PYTHONPATH=ROOT),
    )
    assert p_ir.returncode == 0 and "; Hitherto SSA IR" in p_ir.stdout, p_ir.stderr

    p_rs = subprocess.run(
        [sys.executable, "-m", "hitherto", "--backend", "rust", os.path.join(ROOT, "examples", "many_stocks.hto")],
        capture_output=True,
        text=True,
        env=dict(os.environ, PYTHONPATH=ROOT),
    )
    assert p_rs.returncode == 0 and "pub fn run(" in p_rs.stdout and "across_panel" in p_rs.stdout, p_rs.stderr

    p_mb = subprocess.run(
        [sys.executable, "-m", "hitherto", "--backend", "rust", os.path.join(ROOT, "examples", "market_beta.hto")],
        capture_output=True,
        text=True,
        env=dict(os.environ, PYTHONPATH=ROOT),
    )
    assert p_mb.returncode == 0 and "pub fn run(" in p_mb.stdout and "hto_rt::paired" in p_mb.stdout, p_mb.stderr


RS_IO_HELPERS = r'''
use std::collections::BTreeMap;
use std::convert::TryInto;
use std::fs::File;
use std::io::{BufReader, BufWriter, Read, Write};

#[allow(dead_code)]
fn read_u32(r: &mut impl Read) -> u32 {
    let mut b = [0u8; 4];
    r.read_exact(&mut b).unwrap();
    u32::from_le_bytes(b)
}
#[allow(dead_code)]
fn read_u64(r: &mut impl Read) -> u64 {
    let mut b = [0u8; 8];
    r.read_exact(&mut b).unwrap();
    u64::from_le_bytes(b)
}
#[allow(dead_code)]
fn read_stream(r: &mut impl Read) -> hto_rt::Stream {
    let n = read_u64(r) as usize;
    let mut tb = vec![0u8; n * 8];
    r.read_exact(&mut tb).unwrap();
    let mut ts = Vec::with_capacity(n);
    for c in tb.chunks_exact(8) { ts.push(i64::from_le_bytes(c.try_into().unwrap())); }
    let mut vb = vec![0u8; n * 8];
    r.read_exact(&mut vb).unwrap();
    let mut val = Vec::with_capacity(n);
    for c in vb.chunks_exact(8) { val.push(f64::from_le_bytes(c.try_into().unwrap())); }
    hto_rt::Stream::from_vecs(ts, val)
}
#[allow(dead_code)]
fn write_stream(w: &mut impl Write, s: &hto_rt::Stream) {
    w.write_all(&(s.len() as u64).to_le_bytes()).unwrap();
    for &t in &s.ts { w.write_all(&t.to_le_bytes()).unwrap(); }
    for &v in &s.val { w.write_all(&v.to_le_bytes()).unwrap(); }
}
#[allow(dead_code)]
fn read_panel(r: &mut impl Read) -> hto_rt::Panel {
    let ns = read_u32(r) as usize;
    let mut p = BTreeMap::new();
    for _ in 0..ns {
        let sl = read_u32(r) as usize;
        let mut sb = vec![0u8; sl];
        r.read_exact(&mut sb).unwrap();
        p.insert(String::from_utf8(sb).unwrap(), read_stream(r));
    }
    p
}
#[allow(dead_code)]
fn write_panel(w: &mut impl Write, p: &hto_rt::Panel) {
    w.write_all(&(p.len() as u32).to_le_bytes()).unwrap();
    for (sym, s) in p {
        let sb = sym.as_bytes();
        w.write_all(&(sb.len() as u32).to_le_bytes()).unwrap();
        w.write_all(sb).unwrap();
        write_stream(w, s);
    }
}
'''


def check_rust_pipeline_fill(rustc, tmp):
    rng = np.random.default_rng(42)
    base = pd.Timestamp("2020-01-30 09:30:00")
    mid_dt = np.cumsum(rng.integers(50_000_000, 800_000_000, size=600))
    flow_dt = np.cumsum(rng.integers(30_000_000, 600_000_000, size=700))
    mid = pd.Series(100.0 + np.cumsum(rng.normal(0.0, 0.05, size=len(mid_dt))),
                    index=base + pd.to_timedelta(mid_dt, unit="ns"))
    flow = pd.Series(rng.choice([-100.0, -50.0, 50.0, 100.0, 200.0], size=len(flow_dt)),
                     index=base + pd.to_timedelta(flow_dt, unit="ns"))

    ex = os.path.join(ROOT, "examples", "pipeline_fill.hto")
    pd_out = hitherto.compile_file(ex, backend="pandas").run(mid=mid, flow=flow)
    rs_code = hitherto.compile_file(ex, backend="rust").python

    with open(os.path.join(tmp, "pipeline_fill.rs"), "w", encoding="utf-8") as f:
        f.write(rs_code)
    with open(os.path.join(tmp, "pf_in.bin"), "wb") as f:
        write_stream_bin(f, mid)
        write_stream_bin(f, flow)

    main_rs = (
        "extern crate pipeline_fill;\nuse pipeline_fill::hto_rt;\n"
        + RS_IO_HELPERS
        + r'''
fn main() {
    let mut r = BufReader::new(File::open("pf_in.bin").unwrap());
    let mid = read_stream(&mut r);
    let flow = read_stream(&mut r);
    let out = pipeline_fill::run(&mid, &flow);
    let mut w = BufWriter::new(File::create("pf_out.bin").unwrap());
    write_stream(&mut w, &out.momentum);
    write_stream(&mut w, &out.imbalance);
    write_stream(&mut w, &out.fwd_ret);
    w.flush().unwrap();
}
'''
    )
    with open(os.path.join(tmp, "pf_main.rs"), "w", encoding="utf-8") as f:
        f.write(main_rs)

    subprocess.run(
        [rustc, "-O", "--crate-type", "lib", os.path.join(tmp, "pipeline_fill.rs"),
         "-o", os.path.join(tmp, "libpipeline_fill.rlib")],
        cwd=tmp, check=True,
    )
    subprocess.run(
        [rustc, "-O", os.path.join(tmp, "pf_main.rs"),
         "--extern", f"pipeline_fill={os.path.join(tmp, 'libpipeline_fill.rlib')}",
         "-o", os.path.join(tmp, "pf_main")],
        cwd=tmp, check=True,
    )
    subprocess.run([os.path.join(tmp, "pf_main")], cwd=tmp, check=True)

    with open(os.path.join(tmp, "pf_out.bin"), "rb") as f:
        rmom = read_stream_bin(f)
        rimb = read_stream_bin(f)
        rfwd = read_stream_bin(f)

    assert_series_bit_identical("rust.pipeline_fill.momentum", pd_out["features"]["momentum"], *rmom)
    assert_series_bit_identical("rust.pipeline_fill.imbalance", pd_out["features"]["imbalance"], *rimb)
    assert_series_bit_identical("rust.pipeline_fill.fwd_ret", pd_out["labels"]["fwd_ret"], *rfwd)


def check_rust_many_stocks(rustc, tmp):
    rng = np.random.default_rng(7)
    base = pd.Timestamp("2020-01-30 09:30:00")
    syms = ["AAPL", "MSFT", "NVDA", "TSLA", "AMD", "META"]
    mid, flow = {}, {}
    for idx_s, sym in enumerate(syms):
        start_off = idx_s * 5_000_000_000
        dt_m = start_off + np.cumsum(rng.integers(200_000_000, 1_500_000_000, size=250))
        dt_f = start_off + np.cumsum(rng.integers(200_000_000, 1_500_000_000, size=250))
        mid[sym] = pd.Series(50.0 + idx_s * 20.0 + np.cumsum(rng.normal(0, 0.05, size=250)),
                             index=base + pd.to_timedelta(dt_m, unit="ns"))
        flow[sym] = pd.Series(rng.choice([-100.0, 50.0, 100.0], size=250),
                              index=base + pd.to_timedelta(dt_f, unit="ns"))
    dt_i = np.cumsum(rng.integers(300_000_000, 900_000_000, size=400))
    index = pd.Series(300.0 + np.cumsum(rng.normal(0, 0.02, size=400)),
                      index=base + pd.to_timedelta(dt_i, unit="ns"))

    ex = os.path.join(ROOT, "examples", "many_stocks.hto")
    pd_out = hitherto.compile_file(ex, backend="pandas").run(mid=mid, flow=flow, index=index)
    rs_code = hitherto.compile_file(ex, backend="rust").python

    with open(os.path.join(tmp, "many_stocks.rs"), "w", encoding="utf-8") as f:
        f.write(rs_code)
    with open(os.path.join(tmp, "ms_in.bin"), "wb") as f:
        write_panel_bin(f, mid)
        write_panel_bin(f, flow)
        write_stream_bin(f, index)

    main_rs = (
        "extern crate many_stocks;\nuse many_stocks::hto_rt;\n"
        + RS_IO_HELPERS
        + r'''
fn main() {
    let mut r = BufReader::new(File::open("ms_in.bin").unwrap());
    let mid = read_panel(&mut r);
    let flow = read_panel(&mut r);
    let index = read_stream(&mut r);
    let out = many_stocks::run(&mid, &flow, &index);
    let mut w = BufWriter::new(File::create("ms_out.bin").unwrap());
    write_panel(&mut w, &out.momentum);
    write_panel(&mut w, &out.imbalance);
    write_panel(&mut w, &out.excess);
    write_panel(&mut w, &out.relative);
    write_panel(&mut w, &out.vs_market);
    write_panel(&mut w, &out.strength);
    write_panel(&mut w, &out.fwd_ret);
    w.flush().unwrap();
}
'''
    )
    with open(os.path.join(tmp, "ms_main.rs"), "w", encoding="utf-8") as f:
        f.write(main_rs)

    subprocess.run(
        [rustc, "-O", "--crate-type", "lib", os.path.join(tmp, "many_stocks.rs"),
         "-o", os.path.join(tmp, "libmany_stocks.rlib")],
        cwd=tmp, check=True,
    )
    subprocess.run(
        [rustc, "-O", os.path.join(tmp, "ms_main.rs"),
         "--extern", f"many_stocks={os.path.join(tmp, 'libmany_stocks.rlib')}",
         "-o", os.path.join(tmp, "ms_main")],
        cwd=tmp, check=True,
    )
    subprocess.run([os.path.join(tmp, "ms_main")], cwd=tmp, check=True)

    names = ("momentum", "imbalance", "excess", "relative", "vs_market", "strength", "fwd_ret")
    # `relative` and `vs_market` go through `across(..., demean/mean)` which delegates to
    # pandas DataFrame.mean(axis=1); keep a small tolerance only on those two cross-sectional
    # reductions, and demand bit-for-bit equality on all rolling sum/mean/std and exact outputs.
    bit_exact = {"momentum", "imbalance", "excess", "strength", "fwd_ret"}
    pd_all = {**pd_out["features"], **pd_out["labels"]}
    with open(os.path.join(tmp, "ms_out.bin"), "rb") as f:
        for name in names:
            rp = read_panel_bin(f)
            pp = pd_all[name]
            assert sorted(rp.keys()) == sorted(pp.keys())
            for sym in sorted(pp.keys()):
                if name in bit_exact:
                    assert_series_bit_identical(f"rust.many_stocks.{name}[{sym}]", pp[sym], *rp[sym])
                else:
                    assert_series_parity(f"rust.many_stocks.{name}[{sym}]", pp[sym], *rp[sym], tol=1e-12)


def check_rust_rolling_own_rows(rustc, tmp):
    """Test trailing rolling sum/mean/std bit-equality on cases where the old
    incremental arithmetic fails:
      1. High level (10,000) with small spread (1e-4) and missing values.
      2. Locality: mutating rows before a window must leave later windows bit-identical.
      3. Infinities: +inf, -inf, mixed signs, repeated infinities, constant finite + inf,
         and infinities leaving a block without poisoning later windows.
      4. Sparse gaps (> 2 widths), negative timestamps, and constant / signed-zero inputs.
    """
    src = """
    input x : Stream[event, lag 0ms]
    feature s10  = rolling(x, 10s, trailing, sum)
    feature m10  = rolling(x, 10s, trailing, mean)
    feature sd10 = rolling(x, 10s, trailing, std)
    feature s3   = rolling(x, 3s, trailing, sum, 2)
    feature m3   = rolling(x, 3s, trailing, mean, 2)
    feature sd3  = rolling(x, 3s, trailing, std, 3)
    """
    pd_prog = hitherto.compile(src, name="roll_check.hto", backend="pandas")
    rs_code = hitherto.compile(src, name="roll_check.hto", backend="rust").python

    rng = np.random.default_rng(10000)
    base = pd.Timestamp("2020-01-30 09:30:00")

    # Case 1: Level 10,000 + small spread 1e-4, with NaNs, plus prefix-mutated twin.
    n = 600
    dt = np.cumsum(rng.integers(100_000_000, 900_000_000, size=n))
    idx_hi = base + pd.to_timedelta(dt, unit="ns")
    vals_hi = 10000.0 + rng.normal(0.0, 1e-4, size=n)
    vals_hi[rng.random(n) < 0.15] = np.nan
    s_hi = pd.Series(vals_hi, index=idx_hi)

    s_hi_mut = s_hi.copy()
    s_hi_mut.iloc[:200] = 1e7 + rng.normal(0.0, 50.0, size=200)
    cut_after = idx_hi[199] + pd.Timedelta("10s")

    # Case 2: Infinities in all combinations.
    inf_vals = np.array([
        1.0, 2.0, np.inf, 3.0, 4.0,
        np.nan, np.inf, np.inf, np.nan,
        -np.inf, -np.inf, np.nan,
        5.0, 5.0, np.inf, 5.0, 5.0,
        10.0, 10.0, 10.0, 10.0, 10.0,
        -np.inf, 1.0, np.inf, 2.0, 3.0,
        np.nan, np.nan, np.nan,
        10000.0, 10000.0001, 9999.9999, 10000.0002,
    ], dtype="float64")
    s_inf = pd.Series(inf_vals, index=base + pd.to_timedelta(np.arange(1, len(inf_vals) + 1) * 1_000_000_000, unit="ns"))

    # Case 3: Negative timestamps, sparse gaps (> 2 widths), and signed zeros.
    neg_ts = np.concatenate([
        np.arange(-30, -10, dtype="int64"),
        np.arange(20, 40, dtype="int64"),
    ]) * 1_000_000_000
    neg_vals = np.where(np.arange(len(neg_ts)) < 10, -0.0, 10000.0 + rng.normal(0.0, 1e-3, size=len(neg_ts)))
    neg_vals[5] = 0.0
    neg_vals[15:20] = np.nan
    s_neg = pd.Series(neg_vals, index=pd.DatetimeIndex(neg_ts.astype("datetime64[ns]")))

    datasets = [("high_level", s_hi), ("high_level_mut", s_hi_mut), ("infinities", s_inf), ("neg_sparse", s_neg)]

    with open(os.path.join(tmp, "roll_check.rs"), "w", encoding="utf-8") as f:
        f.write(rs_code)
    with open(os.path.join(tmp, "rc_in.bin"), "wb") as f:
        f.write(struct.pack("<I", len(datasets)))
        for _, s in datasets:
            write_stream_bin(f, s)

    main_rs = (
        "extern crate roll_check;\nuse roll_check::hto_rt;\n"
        + RS_IO_HELPERS
        + r'''
fn main() {
    let mut r = BufReader::new(File::open("rc_in.bin").unwrap());
    let mut w = BufWriter::new(File::create("rc_out.bin").unwrap());
    let n_ds = read_u32(&mut r);
    for _ in 0..n_ds {
        let x = read_stream(&mut r);
        let out = roll_check::run(&x);
        write_stream(&mut w, &out.s10);
        write_stream(&mut w, &out.m10);
        write_stream(&mut w, &out.sd10);
        write_stream(&mut w, &out.s3);
        write_stream(&mut w, &out.m3);
        write_stream(&mut w, &out.sd3);
    }
    w.flush().unwrap();
}
'''
    )
    with open(os.path.join(tmp, "rc_main.rs"), "w", encoding="utf-8") as f:
        f.write(main_rs)

    subprocess.run(
        [rustc, "-O", "--crate-type", "lib", os.path.join(tmp, "roll_check.rs"),
         "-o", os.path.join(tmp, "libroll_check.rlib")],
        cwd=tmp, check=True,
    )
    subprocess.run(
        [rustc, "-O", os.path.join(tmp, "rc_main.rs"),
         "--extern", f"roll_check={os.path.join(tmp, 'libroll_check.rlib')}",
         "-o", os.path.join(tmp, "rc_main")],
        cwd=tmp, check=True,
    )
    subprocess.run([os.path.join(tmp, "rc_main")], cwd=tmp, check=True)

    feat_names = ("s10", "m10", "sd10", "s3", "m3", "sd3")
    rs_results = {}
    with open(os.path.join(tmp, "rc_out.bin"), "rb") as f:
        for ds_name, s in datasets:
            pd_res = pd_prog.run(x=s)["features"]
            rs_results[ds_name] = {}
            for fn in feat_names:
                rts, rval = read_stream_bin(f)
                rs_results[ds_name][fn] = (rts, rval)
                assert_series_bit_identical(f"rust.{ds_name}.{fn}", pd_res[fn], rts, rval)

    # Prefix-mutation locality: windows starting after cut_after must be bit-identical
    cut_ns = int(cut_after.value)
    for fn in feat_names:
        ts0, v0 = rs_results["high_level"][fn]
        ts1, v1 = rs_results["high_level_mut"][fn]
        mask = ts0 > cut_ns
        assert int(np.sum(mask)) > 100
        a, b = v0[mask], v1[mask]
        assert np.array_equal(np.isnan(a), np.isnan(b)), f"locality NaN mismatch on {fn}"
        ok = ~np.isnan(a)
        assert np.array_equal(a[ok].view(np.uint64), b[ok].view(np.uint64)), (
            f"locality bit mismatch on {fn}: earlier prefix affected later window"
        )


def _build_paired_datasets():
    rng = np.random.default_rng(2026)
    base = pd.Timestamp("2020-01-30 09:30:00")

    # 1. Level-10,000 / spread-1e-4 irregular events with shared + disjoint timestamps + NaNs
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

    # Prefix-mutated twin for locality check
    a_hi_mut = a_hi.copy()
    b_hi_mut = b_hi.copy()
    cut_ts = all_idx[199]
    a_hi_mut.loc[a_hi_mut.index <= cut_ts] = 1e7 + rng.normal(0.0, 50.0, size=int((a_hi_mut.index <= cut_ts).sum()))
    b_hi_mut.loc[b_hi_mut.index <= cut_ts] = -1e7 + rng.normal(0.0, 50.0, size=int((b_hi_mut.index <= cut_ts).sum()))
    cut_after = cut_ts + pd.Timedelta("10s")

    # 2. Edge cases: constant x/y/both, exact 2-pair windows (+1/-1, in-block and cross-block),
    #    paired infinities, unpaired infinities, negative pre-epoch timestamps, sparse gaps.
    edge_sec = np.array([
        # Pre-epoch 2-pair positive (in-block) and cross-block negative
        -29, -27,            # 2 pairs in (-30, -20], +1 corr
        -12, -8,             # 2 pairs spanning block edge -10, -1 corr
        # Constant a, varying b (cov=0, beta=0, corr=NaN)
        11, 12, 13, 14,
        # Varying a, constant b (cov=0, beta=NaN, corr=NaN)
        31, 32, 33, 34,
        # Both constant (cov=0, beta=NaN, corr=NaN)
        51, 52, 53, 54,
        # Paired infinities entering and leaving, plus recovery
        71, 72, 73, 74, 75, 86, 87, 88, 89,
        # Unpaired infinities alongside finite pairs (must NOT poison window)
        111, 112, 113, 114, 115,
        # Exactly 2 finite pairs with missing rows in between
        141, 143, 145, 147,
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
    ], dtype="float64")
    edge_idx = pd.DatetimeIndex(edge_sec.astype("datetime64[ns]"))
    a_edge = pd.Series(edge_a, index=edge_idx)
    b_edge = pd.Series(edge_b, index=edge_idx)

    return a_hi, b_hi, a_hi_mut, b_hi_mut, cut_after, a_edge, b_edge


def check_rust_paired(rustc, tmp):
    """Comprehensive paired() suite for Rust:
      - stream/stream on events (level 10,000/spread 1e-4, locality, constant, inf, 2-pair, min_count)
      - stream/stream on bars
      - centred windows (even & odd widths)
      - panel vs stream (examples/market_beta.hto)
      - stream vs panel and panel vs panel with different symbol sets
    """
    a_hi, b_hi, a_hi_mut, b_hi_mut, cut_after, a_edge, b_edge = _build_paired_datasets()

    # 1. Stream/stream trailing on events + bars
    ev_src = """
    input a : Stream[event, lag 0ms]
    input b : Stream[event, lag 0ms]
    feature cov10   = paired(a, b, 10s, trailing, cov)
    feature corr10  = paired(a, b, 10s, trailing, corr)
    feature beta10  = paired(a, b, 10s, trailing, beta)
    feature cov5_4  = paired(a, b, 5s, trailing, cov, 4)
    feature corr5_4 = paired(a, b, 5s, trailing, corr, 4)
    feature beta5_4 = paired(a, b, 5s, trailing, beta, 4)
    """
    bar_src = """
    input a : Stream[event, lag 0ms]
    input b : Stream[event, lag 0ms]
    let ba = bar(a, 1s, mean)
    let bb = bar(b, 1s, mean)
    feature cov_bar  = paired(ba, bb, 15s, trailing, cov, 5)
    feature corr_bar = paired(ba, bb, 15s, trailing, corr, 5)
    feature beta_bar = paired(ba, bb, 15s, trailing, beta, 5)
    """
    ctr_src = """
    input a : Stream[event, lag 0ms]
    input b : Stream[event, lag 0ms]
    label c_cov  = paired(a, b, 10s, centred, cov)
    label c_corr = paired(a, b, 10s, centred, corr)
    label c_beta = paired(a, b, 10s, centred, beta)
    label c_odd  = paired(a, b, 7s, centred, corr, 3)
    label c_bar  = paired(bar(a, 1s, mean), bar(b, 1s, mean), 10s, centred, cov)
    """
    pan_src = """
    input p1  : Panel[event, lag 0ms]
    input p2  : Panel[event, lag 0ms]
    input idx : Stream[event, lag 0ms]
    feature pp_cov  = paired(p1, p2, 10s, trailing, cov)
    feature pp_corr = paired(p1, p2, 10s, trailing, corr, 3)
    feature pp_beta = paired(p1, p2, 10s, trailing, beta)
    feature sp_beta = paired(idx, p1, 10s, trailing, beta)
    feature sp_corr = paired(idx, p1, 10s, trailing, corr)
    """

    pd_ev = hitherto.compile(ev_src, name="paired_ev.hto", backend="pandas")
    pd_bar = hitherto.compile(bar_src, name="paired_bar.hto", backend="pandas")
    pd_ctr = hitherto.compile(ctr_src, name="paired_ctr.hto", backend="pandas")
    pd_pan = hitherto.compile(pan_src, name="paired_pan.hto", backend="pandas")
    mb_path = os.path.join(ROOT, "examples", "market_beta.hto")
    pd_mb = hitherto.compile_file(mb_path, backend="pandas")

    crates = [
        ("paired_ev", hitherto.compile(ev_src, name="paired_ev.hto", backend="rust").python),
        ("paired_bar", hitherto.compile(bar_src, name="paired_bar.hto", backend="rust").python),
        ("paired_ctr", hitherto.compile(ctr_src, name="paired_ctr.hto", backend="rust").python),
        ("paired_pan", hitherto.compile(pan_src, name="paired_pan.hto", backend="rust").python),
        ("market_beta", hitherto.compile_file(mb_path, backend="rust").python),
    ]
    for cname, code in crates:
        with open(os.path.join(tmp, f"{cname}.rs"), "w", encoding="utf-8") as f:
            f.write(code)
        subprocess.run(
            [rustc, "-O", "--crate-type", "lib", os.path.join(tmp, f"{cname}.rs"),
             "-o", os.path.join(tmp, f"lib{cname}.rlib")],
            cwd=tmp, check=True,
        )

    # Panel datasets: different symbol sets for panel/panel, earlier index for stream/panel,
    # and synthetic multi-stock market_beta dataset (at least 90 minutes so 60min/30-pair fills).
    rng = np.random.default_rng(314)
    base = pd.Timestamp("2020-01-30 09:30:00")
    p1 = {
        "AAPL": a_hi.iloc[20:220],
        "MSFT": pd.Series(
            np.concatenate([np.full(40, 50.0), 50.0 + rng.normal(0.0, 0.1, size=80)]),
            index=base + pd.to_timedelta(np.cumsum(rng.integers(500_000_000, 1_500_000_000, size=120)), unit="ns"),
        ),
        "ONLY_A": a_hi.iloc[50:120],
    }
    p2 = {
        "AAPL": b_hi.iloc[10:230],
        "MSFT": pd.Series(
            50.0 + rng.normal(0.0, 0.1, size=110),
            index=p1["MSFT"].index[:110],
        ),
        "ONLY_B": b_hi.iloc[40:110],
    }
    idx_early = pd.Series(
        10000.0 + rng.normal(0.0, 1e-4, size=250),
        index=pd.DatetimeIndex(
            np.concatenate([
                (base - pd.Timedelta("30s") + pd.to_timedelta(np.arange(1, 31) * 1_000_000_000, unit="ns")).asi8,
                a_hi.index[:220].asi8,
            ])
        ),
    )

    # Market beta synthetic dataset (100 minutes of trades for 4 stocks + index)
    mb_mid = {}
    mb_idx_dt = np.cumsum(rng.integers(2_000_000_000, 15_000_000_000, size=700))
    mb_index = pd.Series(
        300.0 + np.cumsum(rng.normal(0.0, 0.05, size=len(mb_idx_dt))),
        index=base + pd.to_timedelta(mb_idx_dt, unit="ns"),
    )
    for k, sym in enumerate(["AAPL", "FLAT", "LATE", "NVDA"]):
        start_ns = 1800_000_000_000 if sym == "LATE" else k * 30_000_000_000
        dt = start_ns + np.cumsum(rng.integers(3_000_000_000, 20_000_000_000, size=500))
        if sym == "FLAT":
            vals = np.full(len(dt), 42.0)
        else:
            vals = 80.0 + 15.0 * k + np.cumsum(rng.normal(0.0, 0.08, size=len(dt)))
        mb_mid[sym] = pd.Series(vals, index=base + pd.to_timedelta(dt, unit="ns"))

    ev_datasets = [("high_level", a_hi, b_hi), ("high_level_mut", a_hi_mut, b_hi_mut), ("edge", a_edge, b_edge)]
    with open(os.path.join(tmp, "paired_in.bin"), "wb") as f:
        f.write(struct.pack("<I", len(ev_datasets)))
        for _, sa, sb in ev_datasets:
            write_stream_bin(f, sa)
            write_stream_bin(f, sb)
        write_panel_bin(f, p1)
        write_panel_bin(f, p2)
        write_stream_bin(f, idx_early)
        write_panel_bin(f, mb_mid)
        write_stream_bin(f, mb_index)

    main_rs = (
        "extern crate paired_ev;\nextern crate paired_bar;\nextern crate paired_ctr;\n"
        "extern crate paired_pan;\nextern crate market_beta;\n"
        "use paired_ev::hto_rt;\n"
        + RS_IO_HELPERS
        + r'''
fn to_bar(s: &hto_rt::Stream) -> paired_bar::hto_rt::Stream {
    paired_bar::hto_rt::Stream::from_vecs(s.ts.clone(), s.val.clone())
}
fn from_bar(s: &paired_bar::hto_rt::Stream) -> hto_rt::Stream {
    hto_rt::Stream::from_vecs(s.ts.clone(), s.val.clone())
}
fn to_ctr(s: &hto_rt::Stream) -> paired_ctr::hto_rt::Stream {
    paired_ctr::hto_rt::Stream::from_vecs(s.ts.clone(), s.val.clone())
}
fn from_ctr(s: &paired_ctr::hto_rt::Stream) -> hto_rt::Stream {
    hto_rt::Stream::from_vecs(s.ts.clone(), s.val.clone())
}
fn to_pan_s(s: &hto_rt::Stream) -> paired_pan::hto_rt::Stream {
    paired_pan::hto_rt::Stream::from_vecs(s.ts.clone(), s.val.clone())
}
fn to_pan(p: &hto_rt::Panel) -> paired_pan::hto_rt::Panel {
    p.iter().map(|(k, s)| (k.clone(), to_pan_s(s))).collect()
}
fn from_pan(p: &paired_pan::hto_rt::Panel) -> hto_rt::Panel {
    p.iter().map(|(k, s)| (k.clone(), hto_rt::Stream::from_vecs(s.ts.clone(), s.val.clone()))).collect()
}
fn to_mb_s(s: &hto_rt::Stream) -> market_beta::hto_rt::Stream {
    market_beta::hto_rt::Stream::from_vecs(s.ts.clone(), s.val.clone())
}
fn to_mb_p(p: &hto_rt::Panel) -> market_beta::hto_rt::Panel {
    p.iter().map(|(k, s)| (k.clone(), to_mb_s(s))).collect()
}
fn from_mb_p(p: &market_beta::hto_rt::Panel) -> hto_rt::Panel {
    p.iter().map(|(k, s)| (k.clone(), hto_rt::Stream::from_vecs(s.ts.clone(), s.val.clone()))).collect()
}

fn main() {
    let mut r = BufReader::new(File::open("paired_in.bin").unwrap());
    let mut w = BufWriter::new(File::create("paired_out.bin").unwrap());
    let n_ds = read_u32(&mut r);
    for d in 0..n_ds {
        let a = read_stream(&mut r);
        let b = read_stream(&mut r);
        let ev = paired_ev::run(&a, &b);
        write_stream(&mut w, &ev.cov10);
        write_stream(&mut w, &ev.corr10);
        write_stream(&mut w, &ev.beta10);
        write_stream(&mut w, &ev.cov5_4);
        write_stream(&mut w, &ev.corr5_4);
        write_stream(&mut w, &ev.beta5_4);
        if d == 0 {
            let bo = paired_bar::run(&to_bar(&a), &to_bar(&b));
            write_stream(&mut w, &from_bar(&bo.cov_bar));
            write_stream(&mut w, &from_bar(&bo.corr_bar));
            write_stream(&mut w, &from_bar(&bo.beta_bar));
        }
        if d == 0 || d == 2 {
            let co = paired_ctr::run(&to_ctr(&a), &to_ctr(&b));
            write_stream(&mut w, &from_ctr(&co.c_cov));
            write_stream(&mut w, &from_ctr(&co.c_corr));
            write_stream(&mut w, &from_ctr(&co.c_beta));
            write_stream(&mut w, &from_ctr(&co.c_odd));
            write_stream(&mut w, &from_ctr(&co.c_bar));
        }
    }
    let p1 = read_panel(&mut r);
    let p2 = read_panel(&mut r);
    let idx = read_stream(&mut r);
    let po = paired_pan::run(&to_pan(&p1), &to_pan(&p2), &to_pan_s(&idx));
    write_panel(&mut w, &from_pan(&po.pp_cov));
    write_panel(&mut w, &from_pan(&po.pp_corr));
    write_panel(&mut w, &from_pan(&po.pp_beta));
    write_panel(&mut w, &from_pan(&po.sp_beta));
    write_panel(&mut w, &from_pan(&po.sp_corr));

    let mb_mid = read_panel(&mut r);
    let mb_idx = read_stream(&mut r);
    let mbo = market_beta::run(&to_mb_p(&mb_mid), &to_mb_s(&mb_idx));
    write_panel(&mut w, &from_mb_p(&mbo.exposure));
    write_panel(&mut w, &from_mb_p(&mbo.residual));
    write_panel(&mut w, &from_mb_p(&mbo.fit));
    write_panel(&mut w, &from_mb_p(&mbo.fwd_ret));
    w.flush().unwrap();
}
'''
    )
    with open(os.path.join(tmp, "paired_main.rs"), "w", encoding="utf-8") as f:
        f.write(main_rs)

    cmd = [rustc, "-O", os.path.join(tmp, "paired_main.rs")]
    for cname, _ in crates:
        cmd.extend(["--extern", f"{cname}={os.path.join(tmp, f'lib{cname}.rlib')}"])
    cmd.extend(["-o", os.path.join(tmp, "paired_main")])
    subprocess.run(cmd, cwd=tmp, check=True)
    subprocess.run([os.path.join(tmp, "paired_main")], cwd=tmp, check=True)

    ev_names = ("cov10", "corr10", "beta10", "cov5_4", "corr5_4", "beta5_4")
    bar_names = ("cov_bar", "corr_bar", "beta_bar")
    ctr_names = ("c_cov", "c_corr", "c_beta", "c_odd", "c_bar")
    pan_names = ("pp_cov", "pp_corr", "pp_beta", "sp_beta", "sp_corr")
    mb_names = ("exposure", "residual", "fit", "fwd_ret")

    rs_ev = {}
    with open(os.path.join(tmp, "paired_out.bin"), "rb") as f:
        for d, (ds_name, sa, sb) in enumerate(ev_datasets):
            pd_res = pd_ev.run(a=sa, b=sb)["features"]
            rs_ev[ds_name] = {}
            for fn in ev_names:
                rts, rval = read_stream_bin(f)
                rs_ev[ds_name][fn] = (rts, rval)
                assert_series_bit_identical(f"rust.paired.{ds_name}.{fn}", pd_res[fn], rts, rval)
            if d == 0:
                pd_bres = pd_bar.run(a=sa, b=sb)["features"]
                for fn in bar_names:
                    rts, rval = read_stream_bin(f)
                    assert_series_bit_identical(f"rust.paired.bars.{fn}", pd_bres[fn], rts, rval)
            if d in (0, 2):
                pd_cres = pd_ctr.run(a=sa, b=sb)["labels"]
                for fn in ctr_names:
                    rts, rval = read_stream_bin(f)
                    # Centred windows in pandas use pandas' rolling sums about a single series-wide shift;
                    # allow 1e-11 relative tolerance while requiring exact timestamps and NaN masks.
                    assert_series_parity(f"rust.paired.centred.{ds_name}.{fn}", pd_cres[fn], rts, rval, tol=1e-11)

        # Panel/panel + stream/panel
        pd_pres = pd_pan.run(p1=p1, p2=p2, idx=idx_early)["features"]
        for fn in pan_names:
            rp = read_panel_bin(f)
            pp = pd_pres[fn]
            assert sorted(rp.keys()) == sorted(pp.keys()), f"rust.paired.pan.{fn}: symbol mismatch"
            for sym in sorted(pp.keys()):
                assert_series_bit_identical(f"rust.paired.pan.{fn}[{sym}]", pp[sym], *rp[sym])

        # market_beta.hto (panel vs stream)
        pd_mres = pd_mb.run(mid=mb_mid, index=mb_index)
        pd_mall = {**pd_mres["features"], **pd_mres["labels"]}
        for fn in mb_names:
            rp = read_panel_bin(f)
            pp = pd_mall[fn]
            assert sorted(rp.keys()) == sorted(pp.keys()), f"rust.market_beta.{fn}: symbol mismatch"
            for sym in sorted(pp.keys()):
                assert_series_bit_identical(f"rust.market_beta.{fn}[{sym}]", pp[sym], *rp[sym])

    # Verify prefix-mutation locality on paired trailing outputs
    cut_ns = int(cut_after.value)
    for fn in ev_names:
        ts0, v0 = rs_ev["high_level"][fn]
        ts1, v1 = rs_ev["high_level_mut"][fn]
        mask = ts0 > cut_ns
        assert int(np.sum(mask)) > 100
        a, b = v0[mask], v1[mask]
        assert np.array_equal(np.isnan(a), np.isnan(b)), f"paired locality NaN mismatch on {fn}"
        ok = ~np.isnan(a)
        assert np.array_equal(a[ok].view(np.uint64), b[ok].view(np.uint64)), (
            f"paired locality bit mismatch on {fn}: earlier prefix affected later window"
        )

    # Sanity-check exact edge-case semantics on Rust output
    _, corr_edge = rs_ev["edge"]["corr10"]
    _, beta_edge = rs_ev["edge"]["beta10"]
    _, cov_edge = rs_ev["edge"]["cov10"]
    # Index 1: 2-pair positive (+1.0 exact); Index 3: cross-block 2-pair negative (-1.0 exact)
    assert corr_edge[1] == 1.0 and corr_edge[3] == -1.0
    # Constant a, varying b (indices 5..7): cov=0, beta=0, corr=NaN
    assert cov_edge[7] == 0.0 and beta_edge[7] == 0.0 and np.isnan(corr_edge[7])
    # Varying a, constant b (indices 9..11): cov=0, beta=NaN, corr=NaN
    assert cov_edge[11] == 0.0 and np.isnan(beta_edge[11]) and np.isnan(corr_edge[11])
    # Paired inf at idx 18 poisons idx 18..20, then recovers at idx 22..24
    assert np.isnan(cov_edge[18]) and np.isnan(beta_edge[20]) and not np.isnan(corr_edge[24])
    # Unpaired inf at idx 26 & 28 does NOT poison idx 29 (3 finite pairs: idx 25, 27, 29)
    assert not np.isnan(corr_edge[29]) and not np.isnan(beta_edge[29])


def main():
    check_ir_optimizations()
    check_rust_codegen_and_cli()
    rustc = find_rustc()
    with tempfile.TemporaryDirectory(prefix="hto-rust-test-") as tmp:
        shutil.copy2(os.path.join(ROOT, "runtime", "hto_rt.rs"), os.path.join(tmp, "hto_rt.rs"))
        check_rust_pipeline_fill(rustc, tmp)
        check_rust_many_stocks(rustc, tmp)
        check_rust_rolling_own_rows(rustc, tmp)
        check_rust_paired(rustc, tmp)
    print(
        f"hitherto --ir & --backend rust verified ({rustc} -O): constant/algebraic/shift folding, "
        "global CSE, DCE, 6 leak programs refused identically, pipeline_fill + many_stocks + "
        "own-rows rolling + paired (events, bars, centred, panel/stream, stream/panel, panel/panel, "
        "market_beta) bit-identical to pandas on trailing windows, CLI passed"
    )
    return 0


if __name__ == "__main__":
    sys.exit(main())
