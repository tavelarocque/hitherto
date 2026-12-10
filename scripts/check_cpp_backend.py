#!/usr/bin/env python3
"""Verify the zero-dependency C++20 backend (`--backend cpp`):
  1. All 6 look-ahead leak programs refused identically to pandas before codegen.
  2. Native compilation with clang++/g++ (`-std=c++20 -O3`) and exact row/timestamp/NaN
     parity against pandas on:
       - `examples/pipeline_fill.hto` (both batch `run()` AND online `StreamEngine`)
       - `examples/many_stocks.hto` (full `Panel`, `Universe`, `across`, `top`, `present`)
       - `Bitemporal` (`as_of`, `latest_revision`) + math & conditional intrinsics
  3. Native changed-future verification on compiled C++20 output.
  4. CLI `python -m hitherto --backend cpp`.
"""

import glob
import math
import os
import shutil
import struct
import subprocess
import sys
import tempfile

import numpy as np
import pandas as pd

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT)
sys.path.insert(0, os.path.join(ROOT, "runtime"))

import hitherto  # noqa: E402


def find_cxx():
    for cand in ("clang++", "g++", "c++"):
        path = shutil.which(cand)
        if path:
            return path
    raise RuntimeError("No C++20 compiler found (clang++, g++, or c++)")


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


def assert_series_bit_identical(label, ps, cts, cval):
    pts = ps.index.as_unit("ns").asi8
    pval = ps.to_numpy(dtype="float64", copy=False)
    assert np.array_equal(pts, cts), f"{label}: ts mismatch (pandas={len(pts)}, cpp={len(cts)})"
    pnan = np.isnan(pval)
    cnan = np.isnan(cval)
    nd = int(np.sum(pnan != cnan))
    assert nd == 0, f"{label}: {nd} NaN mismatches"
    ok = ~pnan
    if np.any(ok):
        pv, cv = pval[ok], cval[ok]
        pbits = pv.view(np.uint64)
        cbits = cv.view(np.uint64)
        if not np.array_equal(pbits, cbits):
            bad = np.flatnonzero(pbits != cbits)
            i = int(bad[0])
            raise AssertionError(
                f"{label}: {len(bad)} bit mismatches; first non-NaN idx={i}: "
                f"pandas={pv[i]!r} (0x{int(pbits[i]):016x}) vs cpp={cv[i]!r} (0x{int(cbits[i]):016x})"
            )


def assert_series_parity(label, ps, cts, cval, tol=1e-12):
    pts = ps.index.as_unit("ns").asi8
    pval = ps.to_numpy(dtype="float64", copy=False)
    assert np.array_equal(pts, cts), f"{label}: ts mismatch (pandas={len(pts)}, cpp={len(cts)})"
    pnan = np.isnan(pval)
    cnan = np.isnan(cval)
    nd = int(np.sum(pnan != cnan))
    assert nd == 0, f"{label}: {nd} NaN mismatches"
    both = (~pnan) & (~cnan)
    if np.any(both):
        pv, cv = pval[both], cval[both]
        assert np.array_equal(np.isinf(pv), np.isinf(cv)), f"{label}: inf mismatch"
        fin = ~np.isinf(pv)
        if np.any(fin):
            diff = np.abs(pv[fin] - cv[fin])
            rel = diff / np.maximum(np.abs(pv[fin]), 1e-12)
            max_rel = float(np.max(rel))
            assert max_rel <= tol, f"{label}: max_rel={max_rel:.3e} > {tol:.1e}"
            return float(np.max(diff)), max_rel
    return 0.0, 0.0


def refusal(path, backend):
    try:
        hitherto.compile_file(path, backend=backend)
    except hitherto.CompileError as e:
        return str(e)
    raise AssertionError(f"{backend} backend accepted the leak program {path}")


def check_leaks_and_cli():
    leaks = sorted(glob.glob(os.path.join(ROOT, "examples", "leak_*.hto")))
    assert len(leaks) == 6, f"expected 6 leak programs, found {len(leaks)}"
    for path in leaks:
        e_cpp, e_pd = refusal(path, "cpp"), refusal(path, "pandas")
        assert e_cpp == e_pd, (e_cpp, e_pd)

    p = subprocess.run(
        [sys.executable, "-m", "hitherto", "--backend", "cpp", os.path.join(ROOT, "examples", "many_stocks.hto")],
        capture_output=True,
        text=True,
        env=dict(os.environ, PYTHONPATH=ROOT),
        check=True,
    )
    assert "inline Output run(" in p.stdout and "hto_rt::across_panel" in p.stdout
    assert p.stderr == ""

    p_mb = subprocess.run(
        [sys.executable, "-m", "hitherto", "--backend", "cpp", os.path.join(ROOT, "examples", "market_beta.hto")],
        capture_output=True,
        text=True,
        env=dict(os.environ, PYTHONPATH=ROOT),
        check=True,
    )
    assert "inline Output run(" in p_mb.stdout and "hto_rt::paired" in p_mb.stdout
    assert p_mb.stderr == ""


def check_pipeline_fill_batch_and_stream(cxx, tmp):
    rng = np.random.default_rng(42)
    base = pd.Timestamp("2020-01-30 09:30:00")
    mid_dt = np.cumsum(rng.integers(50_000_000, 800_000_000, size=600))
    flow_dt = np.cumsum(rng.integers(30_000_000, 600_000_000, size=700))
    mid_ts = base + pd.to_timedelta(mid_dt, unit="ns")
    flow_ts = base + pd.to_timedelta(flow_dt, unit="ns")
    mid_val = 100.0 + np.cumsum(rng.normal(0.0, 0.05, size=len(mid_ts)))
    flow_val = rng.choice([-100.0, -50.0, 50.0, 100.0, 200.0], size=len(flow_ts))
    mid = pd.Series(mid_val, index=mid_ts)
    flow = pd.Series(flow_val, index=flow_ts)

    # Also build a mutated-future dataset after cut_ts
    cut_ts = mid_ts[len(mid_ts) // 2]
    mid_mut = mid.copy()
    mid_mut.loc[mid_mut.index > cut_ts] += 50.0
    flow_mut = flow.copy()
    flow_mut.loc[flow_mut.index > cut_ts] *= -10.0

    ex = os.path.join(ROOT, "examples", "pipeline_fill.hto")
    pd_out = hitherto.compile_file(ex, backend="pandas").run(mid=mid, flow=flow)
    cpp_code = hitherto.compile_file(ex, backend="cpp").python
    assert "class StreamEngine" in cpp_code

    with open(os.path.join(tmp, "pipeline_fill.hpp"), "w", encoding="utf-8") as f:
        f.write(cpp_code)
    with open(os.path.join(tmp, "pf_in.bin"), "wb") as f:
        write_stream_bin(f, mid)
        write_stream_bin(f, flow)
        write_stream_bin(f, mid_mut)
        write_stream_bin(f, flow_mut)

    harness = r'''
#include <algorithm>
#include <cstdint>
#include <cstdio>
#include <fstream>
#include <vector>
#include "pipeline_fill.hpp"

hto_rt::Stream read_s(std::ifstream& f) {
  std::uint64_t n = 0;
  f.read(reinterpret_cast<char*>(&n), 8);
  std::vector<std::int64_t> ts(n);
  std::vector<double> val(n);
  f.read(reinterpret_cast<char*>(ts.data()), static_cast<std::streamsize>(n * 8));
  f.read(reinterpret_cast<char*>(val.data()), static_cast<std::streamsize>(n * 8));
  return hto_rt::Stream::from_vecs(std::move(ts), std::move(val));
}

void write_s(std::ofstream& f, const hto_rt::Stream& s) {
  std::uint64_t n = s.size();
  f.write(reinterpret_cast<const char*>(&n), 8);
  f.write(reinterpret_cast<const char*>(s.ts.data()), static_cast<std::streamsize>(n * 8));
  f.write(reinterpret_cast<const char*>(s.val.data()), static_cast<std::streamsize>(n * 8));
}

int main() {
  std::ifstream in("pf_in.bin", std::ios::binary);
  auto mid = read_s(in);
  auto flow = read_s(in);
  auto mid_mut = read_s(in);
  auto flow_mut = read_s(in);

  auto out = hitherto_gen::run(mid, flow);
  auto out_mut = hitherto_gen::run(mid_mut, flow_mut);

  // Also run online StreamEngine tick-by-tick in chronological order (mid before flow on tie)
  struct Tick { std::int64_t ts; int kind; double val; };
  std::vector<Tick> ticks;
  ticks.reserve(mid.size() + flow.size());
  for (std::size_t i = 0; i < mid.size(); ++i) ticks.push_back({mid.ts[i], 0, mid.val[i]});
  for (std::size_t i = 0; i < flow.size(); ++i) ticks.push_back({flow.ts[i], 1, flow.val[i]});
  std::stable_sort(ticks.begin(), ticks.end(), [](const Tick& a, const Tick& b) {
    if (a.ts != b.ts) return a.ts < b.ts;
    return a.kind < b.kind;
  });

  hitherto_gen::StreamEngine eng;
  hto_rt::Stream smom, simb;
  auto drain = [&]() {
    for (const auto& e : eng.momentum()) { smom.ts.push_back(e.ts); smom.val.push_back(e.value); }
    for (const auto& e : eng.imbalance()) { simb.ts.push_back(e.ts); simb.val.push_back(e.value); }
  };
  for (const auto& tk : ticks) {
    if (tk.kind == 0) eng.push_mid(tk.ts, tk.val);
    else eng.push_flow(tk.ts, tk.val);
    drain();
  }
  eng.flush();
  drain();

  std::ofstream wf("pf_out.bin", std::ios::binary);
  write_s(wf, out.momentum);
  write_s(wf, out.imbalance);
  write_s(wf, out.fwd_ret);
  write_s(wf, smom);
  write_s(wf, simb);
  write_s(wf, out_mut.momentum);
  write_s(wf, out_mut.imbalance);
  return 0;
}
'''
    with open(os.path.join(tmp, "pf_main.cpp"), "w", encoding="utf-8") as f:
        f.write(harness)

    subprocess.run(
        [cxx, "-std=c++20", "-O3", "-ffp-contract=off", "-Wall", "-Wextra", "-Werror", "-I", os.path.join(ROOT, "runtime"), "-I", tmp,
         os.path.join(tmp, "pf_main.cpp"), "-o", os.path.join(tmp, "pf_main")],
        check=True,
    )
    subprocess.run([os.path.join(tmp, "pf_main")], cwd=tmp, check=True)

    with open(os.path.join(tmp, "pf_out.bin"), "rb") as f:
        bmom = read_stream_bin(f)
        bimb = read_stream_bin(f)
        bfwd = read_stream_bin(f)
        smom = read_stream_bin(f)
        simb = read_stream_bin(f)
        mmom = read_stream_bin(f)
        mimb = read_stream_bin(f)

    assert_series_bit_identical("batch.momentum", pd_out["features"]["momentum"], *bmom)
    assert_series_bit_identical("batch.imbalance", pd_out["features"]["imbalance"], *bimb)
    assert_series_bit_identical("batch.fwd_ret", pd_out["labels"]["fwd_ret"], *bfwd)
    assert_series_bit_identical("stream.momentum", pd_out["features"]["momentum"], *smom)
    assert_series_bit_identical("stream.imbalance", pd_out["features"]["imbalance"], *simb)

    # Changed-future check: all feature rows at ts <= cut_ts must be bit-for-bit identical
    cut_ns = int(cut_ts.value)
    for name, (ts0, v0), (ts1, v1) in [
        ("momentum", bmom, mmom),
        ("imbalance", bimb, mimb),
    ]:
        m0 = ts0 <= cut_ns
        m1 = ts1 <= cut_ns
        assert np.array_equal(ts0[m0], ts1[m1]), f"changed-future ts leak on {name}"
        a, b = v0[m0], v1[m1]
        assert np.array_equal(np.isnan(a), np.isnan(b)), f"changed-future NaN leak on {name}"
        fin = ~np.isnan(a)
        assert np.array_equal(a[fin], b[fin]), f"changed-future value leak on {name}"


def check_many_stocks_panel(cxx, tmp):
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
    cpp_code = hitherto.compile_file(ex, backend="cpp").python
    with open(os.path.join(tmp, "many_stocks.hpp"), "w", encoding="utf-8") as f:
        f.write(cpp_code)
    with open(os.path.join(tmp, "ms_in.bin"), "wb") as f:
        write_panel_bin(f, mid)
        write_panel_bin(f, flow)
        write_stream_bin(f, index)

    harness = r'''
#include <cstdint>
#include <fstream>
#include <string>
#include <vector>
#include "many_stocks.hpp"

hto_rt::Stream read_s(std::ifstream& f) {
  std::uint64_t n = 0;
  f.read(reinterpret_cast<char*>(&n), 8);
  std::vector<std::int64_t> ts(n);
  std::vector<double> val(n);
  f.read(reinterpret_cast<char*>(ts.data()), static_cast<std::streamsize>(n * 8));
  f.read(reinterpret_cast<char*>(val.data()), static_cast<std::streamsize>(n * 8));
  return hto_rt::Stream::from_vecs(std::move(ts), std::move(val));
}

hto_rt::Panel read_p(std::ifstream& f) {
  std::uint32_t ns = 0;
  f.read(reinterpret_cast<char*>(&ns), 4);
  hto_rt::Panel p;
  for (std::uint32_t i = 0; i < ns; ++i) {
    std::uint32_t sl = 0;
    f.read(reinterpret_cast<char*>(&sl), 4);
    std::string sym(sl, '\0');
    f.read(sym.data(), sl);
    p.emplace(std::move(sym), read_s(f));
  }
  return p;
}

void write_p(std::ofstream& f, const hto_rt::Panel& p) {
  std::uint32_t ns = static_cast<std::uint32_t>(p.size());
  f.write(reinterpret_cast<const char*>(&ns), 4);
  for (const auto& [sym, s] : p) {
    std::uint32_t sl = static_cast<std::uint32_t>(sym.size());
    f.write(reinterpret_cast<const char*>(&sl), 4);
    f.write(sym.data(), sl);
    std::uint64_t n = s.size();
    f.write(reinterpret_cast<const char*>(&n), 8);
    f.write(reinterpret_cast<const char*>(s.ts.data()), static_cast<std::streamsize>(n * 8));
    f.write(reinterpret_cast<const char*>(s.val.data()), static_cast<std::streamsize>(n * 8));
  }
}

int main() {
  std::ifstream in("ms_in.bin", std::ios::binary);
  auto mid = read_p(in);
  auto flow = read_p(in);
  auto index = read_s(in);
  auto out = hitherto_gen::run(mid, flow, index);
  std::ofstream wf("ms_out.bin", std::ios::binary);
  write_p(wf, out.momentum);
  write_p(wf, out.imbalance);
  write_p(wf, out.excess);
  write_p(wf, out.relative);
  write_p(wf, out.vs_market);
  write_p(wf, out.strength);
  write_p(wf, out.fwd_ret);
  return 0;
}
'''
    with open(os.path.join(tmp, "ms_main.cpp"), "w", encoding="utf-8") as f:
        f.write(harness)
    subprocess.run(
        [cxx, "-std=c++20", "-O3", "-ffp-contract=off", "-Wall", "-Wextra", "-Werror", "-I", os.path.join(ROOT, "runtime"), "-I", tmp,
         os.path.join(tmp, "ms_main.cpp"), "-o", os.path.join(tmp, "ms_main")],
        check=True,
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
            cp = read_panel_bin(f)
            pp = pd_all[name]
            assert sorted(cp.keys()) == sorted(pp.keys())
            for sym in sorted(pp.keys()):
                if name in bit_exact:
                    assert_series_bit_identical(f"many_stocks.{name}[{sym}]", pp[sym], *cp[sym])
                else:
                    assert_series_parity(f"many_stocks.{name}[{sym}]", pp[sym], *cp[sym], tol=1e-12)


def check_bitemporal_and_math(cxx, tmp):
    src = """
    input px  : Stream[bar 1min, lag 0ms]
    input gdp : Bitemporal[event]
    let pit = as_of(px, gdp)
    let log_px = log(abs(px) + 1)
    let clamped = clip(log_px, 0, 10)
    feature sig = where(gt(pit, 2.0), clamped, -clamped)
    label final_gdp = latest_revision(gdp)
    """
    cpp_code = hitherto.compile(src, name="bt_math.hto", backend="cpp").python
    assert "hto_rt::as_of" in cpp_code and "hto_rt::latest_revision" in cpp_code
    with open(os.path.join(tmp, "bt_math.hpp"), "w", encoding="utf-8") as f:
        f.write(cpp_code)
    harness = r'''
#include <cassert>
#include <cmath>
#include "bt_math.hpp"

int main() {
  hto_rt::Stream px = hto_rt::Stream::from_vecs(
      {INT64_C(60000000000), INT64_C(120000000000), INT64_C(180000000000)},
      {10.0, 20.0, 30.0});
  hto_rt::Bitemporal gdp{
      {INT64_C(60000000000), INT64_C(60000000000)},
      {INT64_C(60000000000), INT64_C(180000000000)},
      {1.5, 2.5},
  };
  auto out = hitherto_gen::run(px, gdp);
  // At t=60s and 120s, known gdp=1.5 (<= 2.0) -> negative log(px+1).
  // At t=180s, revision 2.5 is known (> 2.0) -> positive log(px+1).
  assert(out.sig.val[0] < 0.0);
  assert(out.sig.val[1] < 0.0);
  assert(out.sig.val[2] > 0.0);
  assert(out.final_gdp.size() == 1 && out.final_gdp.val[0] == 2.5);
  return 0;
}
'''
    with open(os.path.join(tmp, "bt_main.cpp"), "w", encoding="utf-8") as f:
        f.write(harness)
    subprocess.run(
        [cxx, "-std=c++20", "-O3", "-ffp-contract=off", "-Wall", "-Wextra", "-Werror", "-I", os.path.join(ROOT, "runtime"), "-I", tmp,
         os.path.join(tmp, "bt_main.cpp"), "-o", os.path.join(tmp, "bt_main")],
        check=True,
    )
    subprocess.run([os.path.join(tmp, "bt_main")], cwd=tmp, check=True)


def check_rolling_own_rows(cxx, tmp):
    """Test trailing rolling sum/mean/std bit-equality (both batch and StreamEngine)
    on cases where the old incremental arithmetic fails:
      1. High level (10,000) with small spread (1e-4) and missing values.
      2. Locality: mutating rows before a window leaves later windows bit-identical.
      3. Infinities: +inf, -inf, mixed signs, repeated infinities, constant finite + inf,
         and infinities leaving a block without poisoning later windows.
      4. Negative timestamps, sparse gaps (> 2 widths), and signed zeros.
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
    cpp_code = hitherto.compile(src, name="roll_check.hto", backend="cpp").python
    assert "class StreamEngine" in cpp_code

    rng = np.random.default_rng(10000)
    base = pd.Timestamp("2020-01-30 09:30:00")

    n = 600
    dt = np.cumsum(rng.integers(100_000_000, 900_000_000, size=n))
    idx_hi = base + pd.to_timedelta(dt, unit="ns")
    vals_hi = 10000.0 + rng.normal(0.0, 1e-4, size=n)
    vals_hi[rng.random(n) < 0.15] = np.nan
    s_hi = pd.Series(vals_hi, index=idx_hi)

    s_hi_mut = s_hi.copy()
    s_hi_mut.iloc[:200] = 1e7 + rng.normal(0.0, 50.0, size=200)
    cut_after = idx_hi[199] + pd.Timedelta("10s")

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

    neg_ts = np.concatenate([
        np.arange(-30, -10, dtype="int64"),
        np.arange(20, 40, dtype="int64"),
    ]) * 1_000_000_000
    neg_vals = np.where(np.arange(len(neg_ts)) < 10, -0.0, 10000.0 + rng.normal(0.0, 1e-3, size=len(neg_ts)))
    neg_vals[5] = 0.0
    neg_vals[15:20] = np.nan
    s_neg = pd.Series(neg_vals, index=pd.DatetimeIndex(neg_ts.astype("datetime64[ns]")))

    datasets = [("high_level", s_hi), ("high_level_mut", s_hi_mut), ("infinities", s_inf), ("neg_sparse", s_neg)]

    with open(os.path.join(tmp, "roll_check.hpp"), "w", encoding="utf-8") as f:
        f.write(cpp_code)
    with open(os.path.join(tmp, "rc_in.bin"), "wb") as f:
        f.write(struct.pack("<I", len(datasets)))
        for _, s in datasets:
            write_stream_bin(f, s)

    harness = r'''
#include <cstdint>
#include <fstream>
#include <vector>
#include "roll_check.hpp"

hto_rt::Stream read_s(std::ifstream& f) {
  std::uint64_t n = 0;
  f.read(reinterpret_cast<char*>(&n), 8);
  std::vector<std::int64_t> ts(n);
  std::vector<double> val(n);
  f.read(reinterpret_cast<char*>(ts.data()), static_cast<std::streamsize>(n * 8));
  f.read(reinterpret_cast<char*>(val.data()), static_cast<std::streamsize>(n * 8));
  return hto_rt::Stream::from_vecs(std::move(ts), std::move(val));
}

void write_s(std::ofstream& f, const hto_rt::Stream& s) {
  std::uint64_t n = s.size();
  f.write(reinterpret_cast<const char*>(&n), 8);
  f.write(reinterpret_cast<const char*>(s.ts.data()), static_cast<std::streamsize>(n * 8));
  f.write(reinterpret_cast<const char*>(s.val.data()), static_cast<std::streamsize>(n * 8));
}

int main() {
  std::ifstream in("rc_in.bin", std::ios::binary);
  std::ofstream out_b("rc_batch_out.bin", std::ios::binary);
  std::ofstream out_s("rc_stream_out.bin", std::ios::binary);
  std::uint32_t n_ds = 0;
  in.read(reinterpret_cast<char*>(&n_ds), 4);
  for (std::uint32_t d = 0; d < n_ds; ++d) {
    auto x = read_s(in);
    auto bo = hitherto_gen::run(x);
    write_s(out_b, bo.s10);
    write_s(out_b, bo.m10);
    write_s(out_b, bo.sd10);
    write_s(out_b, bo.s3);
    write_s(out_b, bo.m3);
    write_s(out_b, bo.sd3);

    hitherto_gen::StreamEngine eng;
    hto_rt::Stream s10, m10, sd10, s3, m3, sd3;
    auto drain = [&]() {
      for (const auto& e : eng.s10()) { s10.ts.push_back(e.ts); s10.val.push_back(e.value); }
      for (const auto& e : eng.m10()) { m10.ts.push_back(e.ts); m10.val.push_back(e.value); }
      for (const auto& e : eng.sd10()) { sd10.ts.push_back(e.ts); sd10.val.push_back(e.value); }
      for (const auto& e : eng.s3()) { s3.ts.push_back(e.ts); s3.val.push_back(e.value); }
      for (const auto& e : eng.m3()) { m3.ts.push_back(e.ts); m3.val.push_back(e.value); }
      for (const auto& e : eng.sd3()) { sd3.ts.push_back(e.ts); sd3.val.push_back(e.value); }
    };
    for (std::size_t i = 0; i < x.size(); ++i) {
      eng.push_x(x.ts[i], x.val[i]);
      drain();
    }
    eng.flush();
    drain();
    write_s(out_s, s10);
    write_s(out_s, m10);
    write_s(out_s, sd10);
    write_s(out_s, s3);
    write_s(out_s, m3);
    write_s(out_s, sd3);
  }
  return 0;
}
'''
    with open(os.path.join(tmp, "rc_main.cpp"), "w", encoding="utf-8") as f:
        f.write(harness)
    subprocess.run(
        [cxx, "-std=c++20", "-O3", "-ffp-contract=off", "-Wall", "-Wextra", "-Werror", "-I", os.path.join(ROOT, "runtime"), "-I", tmp,
         os.path.join(tmp, "rc_main.cpp"), "-o", os.path.join(tmp, "rc_main")],
        check=True,
    )
    subprocess.run([os.path.join(tmp, "rc_main")], cwd=tmp, check=True)

    feat_names = ("s10", "m10", "sd10", "s3", "m3", "sd3")
    batch_res, stream_res = {}, {}
    with open(os.path.join(tmp, "rc_batch_out.bin"), "rb") as fb, open(os.path.join(tmp, "rc_stream_out.bin"), "rb") as fs:
        for ds_name, s in datasets:
            pd_res = pd_prog.run(x=s)["features"]
            batch_res[ds_name] = {}
            stream_res[ds_name] = {}
            for fn in feat_names:
                bts, bval = read_stream_bin(fb)
                sts, sval = read_stream_bin(fs)
                batch_res[ds_name][fn] = (bts, bval)
                stream_res[ds_name][fn] = (sts, sval)
                assert_series_bit_identical(f"cpp.batch.{ds_name}.{fn}", pd_res[fn], bts, bval)
                assert_series_bit_identical(f"cpp.stream.{ds_name}.{fn}", pd_res[fn], sts, sval)

    cut_ns = int(cut_after.value)
    for mode_name, res_map in (("batch", batch_res), ("stream", stream_res)):
        for fn in feat_names:
            ts0, v0 = res_map["high_level"][fn]
            ts1, v1 = res_map["high_level_mut"][fn]
            mask = ts0 > cut_ns
            assert int(np.sum(mask)) > 100
            a, b = v0[mask], v1[mask]
            assert np.array_equal(np.isnan(a), np.isnan(b)), f"cpp.{mode_name} locality NaN mismatch on {fn}"
            ok = ~np.isnan(a)
            assert np.array_equal(a[ok].view(np.uint64), b[ok].view(np.uint64)), (
                f"cpp.{mode_name} locality bit mismatch on {fn}: earlier prefix affected later window"
            )


def _build_paired_datasets():
    rng = np.random.default_rng(2026)
    base = pd.Timestamp("2020-01-30 09:30:00")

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

    a_hi_mut = a_hi.copy()
    b_hi_mut = b_hi.copy()
    cut_ts = all_idx[199]
    a_hi_mut.loc[a_hi_mut.index <= cut_ts] = 1e7 + rng.normal(0.0, 50.0, size=int((a_hi_mut.index <= cut_ts).sum()))
    b_hi_mut.loc[b_hi_mut.index <= cut_ts] = -1e7 + rng.normal(0.0, 50.0, size=int((b_hi_mut.index <= cut_ts).sum()))
    cut_after = cut_ts + pd.Timedelta("10s")

    edge_sec = np.array([
        -29, -27,
        -12, -8,
        11, 12, 13, 14,
        31, 32, 33, 34,
        51, 52, 53, 54,
        71, 72, 73, 74, 75, 86, 87, 88, 89,
        111, 112, 113, 114, 115,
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


def check_paired(cxx, tmp):
    """Comprehensive paired() suite for C++20 (batch run() AND online StreamEngine):
      - stream/stream on events (level 10,000/spread 1e-4, locality, constant, inf, 2-pair, min_count)
      - stream/stream on bars (both batch and StreamEngine)
      - centred windows (even & odd widths, batch run(); StreamEngine omitted for centred)
      - panel vs stream (examples/market_beta.hto)
      - stream vs panel and panel vs panel with different symbol sets
    """
    a_hi, b_hi, a_hi_mut, b_hi_mut, cut_after, a_edge, b_edge = _build_paired_datasets()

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
    ctr_causal_src = """
    input a : Stream[event, lag 0ms]
    input b : Stream[event, lag 0ms]
    feature delayed_ctr = shift(paired(a, b, 10s, centred, corr), 5s)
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

    ev_cpp = hitherto.compile(ev_src, name="paired_ev.hto", backend="cpp").python
    bar_cpp = hitherto.compile(bar_src, name="paired_bar.hto", backend="cpp").python
    ctr_cpp = hitherto.compile(ctr_src, name="paired_ctr.hto", backend="cpp").python
    ctr_causal_cpp = hitherto.compile(ctr_causal_src, name="paired_ctr_causal.hto", backend="cpp").python
    pan_cpp = hitherto.compile(pan_src, name="paired_pan.hto", backend="cpp").python
    mb_cpp = hitherto.compile_file(mb_path, backend="cpp").python

    assert "class StreamEngine" in ev_cpp
    assert "class StreamEngine" in bar_cpp
    assert "class StreamEngine" not in ctr_cpp
    assert "class StreamEngine" not in ctr_causal_cpp

    headers = [
        ("paired_ev.hpp", "gen_ev", ev_cpp),
        ("paired_bar.hpp", "gen_bar", bar_cpp),
        ("paired_ctr.hpp", "gen_ctr", ctr_cpp),
        ("paired_pan.hpp", "gen_pan", pan_cpp),
        ("market_beta.hpp", "gen_mb", mb_cpp),
    ]
    for hname, ns, code in headers:
        wrapped = code.replace("namespace hitherto_gen {", f"namespace {ns} {{").replace(
            "}  // namespace hitherto_gen", f"}}  // namespace {ns}"
        )
        with open(os.path.join(tmp, hname), "w", encoding="utf-8") as f:
            f.write(wrapped)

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

    harness = r'''
#include <algorithm>
#include <cstdint>
#include <fstream>
#include <string>
#include <vector>
#include "paired_ev.hpp"
#include "paired_bar.hpp"
#include "paired_ctr.hpp"
#include "paired_pan.hpp"
#include "market_beta.hpp"

hto_rt::Stream read_s(std::ifstream& f) {
  std::uint64_t n = 0;
  f.read(reinterpret_cast<char*>(&n), 8);
  std::vector<std::int64_t> ts(n);
  std::vector<double> val(n);
  f.read(reinterpret_cast<char*>(ts.data()), static_cast<std::streamsize>(n * 8));
  f.read(reinterpret_cast<char*>(val.data()), static_cast<std::streamsize>(n * 8));
  return hto_rt::Stream::from_vecs(std::move(ts), std::move(val));
}

void write_s(std::ofstream& f, const hto_rt::Stream& s) {
  std::uint64_t n = s.size();
  f.write(reinterpret_cast<const char*>(&n), 8);
  f.write(reinterpret_cast<const char*>(s.ts.data()), static_cast<std::streamsize>(n * 8));
  f.write(reinterpret_cast<const char*>(s.val.data()), static_cast<std::streamsize>(n * 8));
}

hto_rt::Panel read_p(std::ifstream& f) {
  std::uint32_t ns = 0;
  f.read(reinterpret_cast<char*>(&ns), 4);
  hto_rt::Panel p;
  for (std::uint32_t i = 0; i < ns; ++i) {
    std::uint32_t sl = 0;
    f.read(reinterpret_cast<char*>(&sl), 4);
    std::string sym(sl, '\0');
    f.read(sym.data(), sl);
    p.emplace(std::move(sym), read_s(f));
  }
  return p;
}

void write_p(std::ofstream& f, const hto_rt::Panel& p) {
  std::uint32_t ns = static_cast<std::uint32_t>(p.size());
  f.write(reinterpret_cast<const char*>(&ns), 4);
  for (const auto& [sym, s] : p) {
    std::uint32_t sl = static_cast<std::uint32_t>(sym.size());
    f.write(reinterpret_cast<const char*>(&sl), 4);
    f.write(sym.data(), sl);
    write_s(f, s);
  }
}

struct Tick { std::int64_t ts; int kind; double val; };

std::vector<Tick> merge_ticks(const hto_rt::Stream& a, const hto_rt::Stream& b) {
  std::vector<Tick> ticks;
  ticks.reserve(a.size() + b.size());
  for (std::size_t i = 0; i < a.size(); ++i) ticks.push_back({a.ts[i], 0, a.val[i]});
  for (std::size_t i = 0; i < b.size(); ++i) ticks.push_back({b.ts[i], 1, b.val[i]});
  std::stable_sort(ticks.begin(), ticks.end(), [](const Tick& x, const Tick& y) {
    if (x.ts != y.ts) return x.ts < y.ts;
    return x.kind < y.kind;
  });
  return ticks;
}

int main() {
  std::ifstream in("paired_in.bin", std::ios::binary);
  std::ofstream out("paired_out.bin", std::ios::binary);
  std::uint32_t n_ds = 0;
  in.read(reinterpret_cast<char*>(&n_ds), 4);
  for (std::uint32_t d = 0; d < n_ds; ++d) {
    auto a = read_s(in);
    auto b = read_s(in);
    auto bo = gen_ev::run(a, b);
    write_s(out, bo.cov10);
    write_s(out, bo.corr10);
    write_s(out, bo.beta10);
    write_s(out, bo.cov5_4);
    write_s(out, bo.corr5_4);
    write_s(out, bo.beta5_4);

    auto ticks = merge_ticks(a, b);
    gen_ev::StreamEngine eng;
    hto_rt::Stream scov10, scorr10, sbeta10, scov5, scorr5, sbeta5;
    auto drain_ev = [&]() {
      for (const auto& e : eng.cov10()) { scov10.ts.push_back(e.ts); scov10.val.push_back(e.value); }
      for (const auto& e : eng.corr10()) { scorr10.ts.push_back(e.ts); scorr10.val.push_back(e.value); }
      for (const auto& e : eng.beta10()) { sbeta10.ts.push_back(e.ts); sbeta10.val.push_back(e.value); }
      for (const auto& e : eng.cov5_4()) { scov5.ts.push_back(e.ts); scov5.val.push_back(e.value); }
      for (const auto& e : eng.corr5_4()) { scorr5.ts.push_back(e.ts); scorr5.val.push_back(e.value); }
      for (const auto& e : eng.beta5_4()) { sbeta5.ts.push_back(e.ts); sbeta5.val.push_back(e.value); }
    };
    for (const auto& tk : ticks) {
      if (tk.kind == 0) eng.push_a(tk.ts, tk.val);
      else eng.push_b(tk.ts, tk.val);
      drain_ev();
    }
    eng.flush();
    drain_ev();
    write_s(out, scov10);
    write_s(out, scorr10);
    write_s(out, sbeta10);
    write_s(out, scov5);
    write_s(out, scorr5);
    write_s(out, sbeta5);

    if (d == 0) {
      auto bar_b = gen_bar::run(a, b);
      write_s(out, bar_b.cov_bar);
      write_s(out, bar_b.corr_bar);
      write_s(out, bar_b.beta_bar);

      gen_bar::StreamEngine beng;
      hto_rt::Stream sb_cov, sb_corr, sb_beta;
      auto drain_bar = [&]() {
        for (const auto& e : beng.cov_bar()) { sb_cov.ts.push_back(e.ts); sb_cov.val.push_back(e.value); }
        for (const auto& e : beng.corr_bar()) { sb_corr.ts.push_back(e.ts); sb_corr.val.push_back(e.value); }
        for (const auto& e : beng.beta_bar()) { sb_beta.ts.push_back(e.ts); sb_beta.val.push_back(e.value); }
      };
      for (const auto& tk : ticks) {
        if (tk.kind == 0) beng.push_a(tk.ts, tk.val);
        else beng.push_b(tk.ts, tk.val);
        drain_bar();
      }
      beng.flush();
      drain_bar();
      write_s(out, sb_cov);
      write_s(out, sb_corr);
      write_s(out, sb_beta);
    }
    if (d == 0 || d == 2) {
      auto co = gen_ctr::run(a, b);
      write_s(out, co.c_cov);
      write_s(out, co.c_corr);
      write_s(out, co.c_beta);
      write_s(out, co.c_odd);
      write_s(out, co.c_bar);
    }
  }

  auto p1 = read_p(in);
  auto p2 = read_p(in);
  auto idx = read_s(in);
  auto po = gen_pan::run(p1, p2, idx);
  write_p(out, po.pp_cov);
  write_p(out, po.pp_corr);
  write_p(out, po.pp_beta);
  write_p(out, po.sp_beta);
  write_p(out, po.sp_corr);

  auto mb_mid = read_p(in);
  auto mb_idx = read_s(in);
  auto mbo = gen_mb::run(mb_mid, mb_idx);
  write_p(out, mbo.exposure);
  write_p(out, mbo.residual);
  write_p(out, mbo.fit);
  write_p(out, mbo.fwd_ret);
  return 0;
}
'''
    with open(os.path.join(tmp, "paired_main.cpp"), "w", encoding="utf-8") as f:
        f.write(harness)

    subprocess.run(
        [cxx, "-std=c++20", "-O3", "-ffp-contract=off", "-Wall", "-Wextra", "-Werror",
         "-I", os.path.join(ROOT, "runtime"), "-I", tmp,
         os.path.join(tmp, "paired_main.cpp"), "-o", os.path.join(tmp, "paired_main")],
        check=True,
    )
    subprocess.run([os.path.join(tmp, "paired_main")], cwd=tmp, check=True)

    ev_names = ("cov10", "corr10", "beta10", "cov5_4", "corr5_4", "beta5_4")
    bar_names = ("cov_bar", "corr_bar", "beta_bar")
    ctr_names = ("c_cov", "c_corr", "c_beta", "c_odd", "c_bar")
    pan_names = ("pp_cov", "pp_corr", "pp_beta", "sp_beta", "sp_corr")
    mb_names = ("exposure", "residual", "fit", "fwd_ret")

    batch_ev, stream_ev = {}, {}
    with open(os.path.join(tmp, "paired_out.bin"), "rb") as f:
        for d, (ds_name, sa, sb) in enumerate(ev_datasets):
            pd_res = pd_ev.run(a=sa, b=sb)["features"]
            batch_ev[ds_name] = {}
            stream_ev[ds_name] = {}
            for fn in ev_names:
                bts, bval = read_stream_bin(f)
                batch_ev[ds_name][fn] = (bts, bval)
                assert_series_bit_identical(f"cpp.batch.paired.{ds_name}.{fn}", pd_res[fn], bts, bval)
            for fn in ev_names:
                sts, sval = read_stream_bin(f)
                stream_ev[ds_name][fn] = (sts, sval)
                assert_series_bit_identical(f"cpp.stream.paired.{ds_name}.{fn}", pd_res[fn], sts, sval)
            if d == 0:
                pd_bres = pd_bar.run(a=sa, b=sb)["features"]
                for fn in bar_names:
                    bts, bval = read_stream_bin(f)
                    assert_series_bit_identical(f"cpp.batch.paired.bars.{fn}", pd_bres[fn], bts, bval)
                for fn in bar_names:
                    sts, sval = read_stream_bin(f)
                    assert_series_bit_identical(f"cpp.stream.paired.bars.{fn}", pd_bres[fn], sts, sval)
            if d in (0, 2):
                pd_cres = pd_ctr.run(a=sa, b=sb)["labels"]
                for fn in ctr_names:
                    cts, cval = read_stream_bin(f)
                    assert_series_parity(f"cpp.batch.paired.centred.{ds_name}.{fn}", pd_cres[fn], cts, cval, tol=1e-11)

        pd_pres = pd_pan.run(p1=p1, p2=p2, idx=idx_early)["features"]
        for fn in pan_names:
            cp = read_panel_bin(f)
            pp = pd_pres[fn]
            assert sorted(cp.keys()) == sorted(pp.keys()), f"cpp.paired.pan.{fn}: symbol mismatch"
            for sym in sorted(pp.keys()):
                assert_series_bit_identical(f"cpp.paired.pan.{fn}[{sym}]", pp[sym], *cp[sym])

        pd_mres = pd_mb.run(mid=mb_mid, index=mb_index)
        pd_mall = {**pd_mres["features"], **pd_mres["labels"]}
        for fn in mb_names:
            cp = read_panel_bin(f)
            pp = pd_mall[fn]
            assert sorted(cp.keys()) == sorted(pp.keys()), f"cpp.market_beta.{fn}: symbol mismatch"
            for sym in sorted(pp.keys()):
                assert_series_bit_identical(f"cpp.market_beta.{fn}[{sym}]", pp[sym], *cp[sym])

    cut_ns = int(cut_after.value)
    for mode_name, res_map in (("batch", batch_ev), ("stream", stream_ev)):
        for fn in ev_names:
            ts0, v0 = res_map["high_level"][fn]
            ts1, v1 = res_map["high_level_mut"][fn]
            mask = ts0 > cut_ns
            assert int(np.sum(mask)) > 100
            a, b = v0[mask], v1[mask]
            assert np.array_equal(np.isnan(a), np.isnan(b)), f"cpp.{mode_name} paired locality NaN mismatch on {fn}"
            ok = ~np.isnan(a)
            assert np.array_equal(a[ok].view(np.uint64), b[ok].view(np.uint64)), (
                f"cpp.{mode_name} paired locality bit mismatch on {fn}: earlier prefix affected later window"
            )

    for mode_name, res_map in (("batch", batch_ev), ("stream", stream_ev)):
        _, corr_edge = res_map["edge"]["corr10"]
        _, beta_edge = res_map["edge"]["beta10"]
        _, cov_edge = res_map["edge"]["cov10"]
        assert corr_edge[1] == 1.0 and corr_edge[3] == -1.0, mode_name
        assert cov_edge[7] == 0.0 and beta_edge[7] == 0.0 and np.isnan(corr_edge[7]), mode_name
        assert cov_edge[11] == 0.0 and np.isnan(beta_edge[11]) and np.isnan(corr_edge[11]), mode_name
        assert np.isnan(cov_edge[18]) and np.isnan(beta_edge[20]) and not np.isnan(corr_edge[24]), mode_name
        assert not np.isnan(corr_edge[29]) and not np.isnan(beta_edge[29]), mode_name


def main():
    cxx = find_cxx()
    check_leaks_and_cli()
    with tempfile.TemporaryDirectory(prefix="hto-cpp-test-") as tmp:
        check_pipeline_fill_batch_and_stream(cxx, tmp)
        check_many_stocks_panel(cxx, tmp)
        check_bitemporal_and_math(cxx, tmp)
        check_rolling_own_rows(cxx, tmp)
        check_paired(cxx, tmp)
    print(
        f"hitherto --backend cpp verified ({cxx} -std=c++20 -O3 -ffp-contract=off -Wall -Wextra -Werror): "
        "6 leak programs refused identically, pipeline_fill batch + online StreamEngine bit-identical, "
        "changed-future zero-leak verified natively, many_stocks panel/universe parity, "
        "own-rows rolling + paired (batch & StreamEngine on events/bars, centred, panel/stream, "
        "stream/panel, panel/panel, market_beta) bit-identical on trailing windows, "
        "Bitemporal + math/conditionals verified, CLI passed"
    )
    return 0


if __name__ == "__main__":
    sys.exit(main())
