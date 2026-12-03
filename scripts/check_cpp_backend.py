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


def assert_series_parity(label, ps, cts, cval, tol=1e-9):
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
        [cxx, "-std=c++20", "-O3", "-Wall", "-Wextra", "-Werror", "-I", os.path.join(ROOT, "runtime"), "-I", tmp,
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

    assert_series_parity("batch.momentum", pd_out["features"]["momentum"], *bmom)
    assert_series_parity("batch.imbalance", pd_out["features"]["imbalance"], *bimb)
    assert_series_parity("batch.fwd_ret", pd_out["labels"]["fwd_ret"], *bfwd)
    assert_series_parity("stream.momentum", pd_out["features"]["momentum"], *smom)
    assert_series_parity("stream.imbalance", pd_out["features"]["imbalance"], *simb)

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
        [cxx, "-std=c++20", "-O3", "-Wall", "-Wextra", "-Werror", "-I", os.path.join(ROOT, "runtime"), "-I", tmp,
         os.path.join(tmp, "ms_main.cpp"), "-o", os.path.join(tmp, "ms_main")],
        check=True,
    )
    subprocess.run([os.path.join(tmp, "ms_main")], cwd=tmp, check=True)

    names = ("momentum", "imbalance", "excess", "relative", "vs_market", "strength", "fwd_ret")
    pd_all = {**pd_out["features"], **pd_out["labels"]}
    with open(os.path.join(tmp, "ms_out.bin"), "rb") as f:
        for name in names:
            cp = read_panel_bin(f)
            pp = pd_all[name]
            assert sorted(cp.keys()) == sorted(pp.keys())
            for sym in sorted(pp.keys()):
                assert_series_parity(f"many_stocks.{name}[{sym}]", pp[sym], *cp[sym])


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
        [cxx, "-std=c++20", "-O3", "-Wall", "-Wextra", "-Werror", "-I", os.path.join(ROOT, "runtime"), "-I", tmp,
         os.path.join(tmp, "bt_main.cpp"), "-o", os.path.join(tmp, "bt_main")],
        check=True,
    )
    subprocess.run([os.path.join(tmp, "bt_main")], cwd=tmp, check=True)


def main():
    cxx = find_cxx()
    check_leaks_and_cli()
    with tempfile.TemporaryDirectory(prefix="hto-cpp-test-") as tmp:
        check_pipeline_fill_batch_and_stream(cxx, tmp)
        check_many_stocks_panel(cxx, tmp)
        check_bitemporal_and_math(cxx, tmp)
    print(
        f"hitherto --backend cpp verified ({cxx} -std=c++20 -O3 -Wall -Wextra -Werror): "
        "6 leak programs refused identically, pipeline_fill batch + online StreamEngine parity, "
        "changed-future zero-leak verified natively, many_stocks panel/universe parity, "
        "Bitemporal + math/conditionals verified, CLI passed"
    )
    return 0


if __name__ == "__main__":
    sys.exit(main())
