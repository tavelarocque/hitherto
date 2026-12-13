#!/usr/bin/env python3
"""Run examples/market_beta.hto on the real 200-stock day (2020-01-30) through
pandas, Rust and C++20, require every output row to match pandas to the bit,
and time three runs of each (in-process compute only for Rust and C++).

Needs the panel exported by scripts/export_panel.py (demo/data/panels, which
git ignores), rustc and clang++ or g++. Exit code 0 when all rows match, 1
when any differ, 2 when the panel is not there."""

import os
import shutil
import struct
import subprocess
import sys
import tempfile
import time

import numpy as np
import pandas as pd

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT)
sys.path.insert(0, os.path.join(ROOT, "runtime"))

import hitherto  # noqa: E402

DATA = os.path.join(ROOT, "demo", "data", "panels", "2020-01-30")
PROGRAM = os.path.join(ROOT, "examples", "market_beta.hto")
RUSTC = shutil.which("rustc") or os.path.expanduser("~/.cargo/bin/rustc")
CXX = shutil.which("clang++") or shutil.which("g++") or "c++"


def load(data=None):
    data = data or DATA

    def series(df):
        df = df.sort_values("ts", kind="stable")
        return pd.Series(df["value"].to_numpy(dtype="float64"), index=pd.DatetimeIndex(df["ts"]))

    mid = {
        str(k): series(g)
        for k, g in pd.read_parquet(os.path.join(data, "mid.parquet")).groupby("symbol", sort=True)
    }
    idx = series(pd.read_parquet(os.path.join(data, "index.parquet")))
    return mid, idx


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


def compare_panels(tag, pd_all, got_panels, names):
    total_rows = 0
    total_non_nan = 0
    total_nan_diffs = 0
    total_bit_diffs = 0
    for name in names:
        pp = pd_all[name]
        gp = got_panels[name]
        assert sorted(pp.keys()) == sorted(gp.keys()), f"{tag}.{name}: symbol mismatch"
        for sym in sorted(pp.keys()):
            ps = pp[sym]
            gts, gval = gp[sym]
            pts = ps.index.as_unit("ns").asi8
            pval = ps.to_numpy(dtype="float64", copy=False)
            assert np.array_equal(pts, gts), f"{tag}.{name}[{sym}]: ts mismatch"
            total_rows += len(pts)
            pnan = np.isnan(pval)
            gnan = np.isnan(gval)
            nd = int(np.sum(pnan != gnan))
            total_nan_diffs += nd
            ok = (~pnan) & (~gnan)
            total_non_nan += int(np.sum(ok))
            if np.any(ok):
                bd = int(np.sum(pval[ok].view(np.uint64) != gval[ok].view(np.uint64)))
                total_bit_diffs += bd
    return total_rows, total_non_nan, total_nan_diffs, total_bit_diffs


def main():
    if not os.path.exists(os.path.join(DATA, "mid.parquet")):
        print("the panel for 2020-01-30 is not in demo/data/panels: run scripts/export_panel.py first")
        return 2
    mid, index = load()
    in_rows = sum(len(s) for s in mid.values()) + len(index)
    print(f"Loaded 2020-01-30: {len(mid)} symbols, {sum(len(s) for s in mid.values()):,} mid rows, {len(index):,} index rows ({in_rows:,} total)")

    # Pandas 3 timed runs
    pd_prog = hitherto.compile_file(PROGRAM, backend="pandas")
    pd_times = []
    pd_out = None
    for _ in range(3):
        t0 = time.perf_counter()
        pd_out = pd_prog.run(mid=mid, index=index)
        pd_times.append(time.perf_counter() - t0)
    pd_all = {**pd_out["features"], **pd_out["labels"]}
    names = ("exposure", "residual", "fit", "fwd_ret")
    print(f"Pandas 3 runs: {[round(x, 4) for x in pd_times]} -> best={min(pd_times):.4f}s, median={sorted(pd_times)[1]:.4f}s")

    with tempfile.TemporaryDirectory(prefix="hto-mb-real-") as tmp:
        in_bin = os.path.join(tmp, "mb_in.bin")
        with open(in_bin, "wb") as f:
            write_panel_bin(f, mid)
            write_stream_bin(f, index)

        # Rust
        shutil.copy2(os.path.join(ROOT, "runtime", "hto_rt.rs"), os.path.join(tmp, "hto_rt.rs"))
        rs_code = hitherto.compile_file(PROGRAM, backend="rust").python
        with open(os.path.join(tmp, "market_beta.rs"), "w", encoding="utf-8") as f:
            f.write(rs_code)
        rs_main = r'''
extern crate market_beta;
use market_beta::hto_rt;
use std::collections::BTreeMap;
use std::convert::TryInto;
use std::fs::File;
use std::io::{BufReader, BufWriter, Read, Write};
use std::time::Instant;

fn read_u32(r: &mut impl Read) -> u32 {
    let mut b = [0u8; 4]; r.read_exact(&mut b).unwrap(); u32::from_le_bytes(b)
}
fn read_u64(r: &mut impl Read) -> u64 {
    let mut b = [0u8; 8]; r.read_exact(&mut b).unwrap(); u64::from_le_bytes(b)
}
fn read_stream(r: &mut impl Read) -> hto_rt::Stream {
    let n = read_u64(r) as usize;
    let mut tb = vec![0u8; n * 8]; r.read_exact(&mut tb).unwrap();
    let mut ts = Vec::with_capacity(n);
    for c in tb.chunks_exact(8) { ts.push(i64::from_le_bytes(c.try_into().unwrap())); }
    let mut vb = vec![0u8; n * 8]; r.read_exact(&mut vb).unwrap();
    let mut val = Vec::with_capacity(n);
    for c in vb.chunks_exact(8) { val.push(f64::from_le_bytes(c.try_into().unwrap())); }
    hto_rt::Stream::from_vecs(ts, val)
}
fn write_stream(w: &mut impl Write, s: &hto_rt::Stream) {
    w.write_all(&(s.len() as u64).to_le_bytes()).unwrap();
    for &t in &s.ts { w.write_all(&t.to_le_bytes()).unwrap(); }
    for &v in &s.val { w.write_all(&v.to_le_bytes()).unwrap(); }
}
fn read_panel(r: &mut impl Read) -> hto_rt::Panel {
    let ns = read_u32(r) as usize;
    let mut p = BTreeMap::new();
    for _ in 0..ns {
        let sl = read_u32(r) as usize;
        let mut sb = vec![0u8; sl]; r.read_exact(&mut sb).unwrap();
        p.insert(String::from_utf8(sb).unwrap(), read_stream(r));
    }
    p
}
fn write_panel(w: &mut impl Write, p: &hto_rt::Panel) {
    w.write_all(&(p.len() as u32).to_le_bytes()).unwrap();
    for (sym, s) in p {
        let sb = sym.as_bytes();
        w.write_all(&(sb.len() as u32).to_le_bytes()).unwrap();
        w.write_all(sb).unwrap();
        write_stream(w, s);
    }
}

fn main() {
    let mut r = BufReader::new(File::open("mb_in.bin").unwrap());
    let mid = read_panel(&mut r);
    let index = read_stream(&mut r);
    let mut times = Vec::new();
    let mut last = None;
    for _ in 0..3 {
        let t0 = Instant::now();
        let out = market_beta::run(&mid, &index);
        times.push(t0.elapsed().as_secs_f64());
        last = Some(out);
    }
    println!("RUST_TIMES {:.6} {:.6} {:.6}", times[0], times[1], times[2]);
    let out = last.unwrap();
    let mut w = BufWriter::new(File::create("mb_rs_out.bin").unwrap());
    write_panel(&mut w, &out.exposure);
    write_panel(&mut w, &out.residual);
    write_panel(&mut w, &out.fit);
    write_panel(&mut w, &out.fwd_ret);
    w.flush().unwrap();
}
'''
        with open(os.path.join(tmp, "rs_main.rs"), "w", encoding="utf-8") as f:
            f.write(rs_main)
        subprocess.run(
            [RUSTC, "-O", "--crate-type", "lib", os.path.join(tmp, "market_beta.rs"),
             "-o", os.path.join(tmp, "libmarket_beta.rlib")],
            cwd=tmp, check=True,
        )
        subprocess.run(
            [RUSTC, "-O", os.path.join(tmp, "rs_main.rs"),
             "--extern", f"market_beta={os.path.join(tmp, 'libmarket_beta.rlib')}",
             "-o", os.path.join(tmp, "rs_main")],
            cwd=tmp, check=True,
        )
        p_rs = subprocess.run([os.path.join(tmp, "rs_main")], cwd=tmp, check=True, capture_output=True, text=True)
        rs_times = [float(x) for x in p_rs.stdout.strip().split()[1:]]
        rs_panels = {}
        with open(os.path.join(tmp, "mb_rs_out.bin"), "rb") as f:
            for name in names:
                rs_panels[name] = read_panel_bin(f)
        rs_rows, rs_non_nan, rs_nan_d, rs_bit_d = compare_panels("rust", pd_all, rs_panels, names)
        print(
            f"Rust (-O) 3 runs: {[round(x, 6) for x in rs_times]} -> best={min(rs_times):.4f}s, "
            f"median={sorted(rs_times)[1]:.4f}s | rows={rs_rows:,} (non-NaN={rs_non_nan:,}), "
            f"nan_diffs={rs_nan_d}, bit_diffs={rs_bit_d}"
        )

        # C++20
        cpp_code = hitherto.compile_file(PROGRAM, backend="cpp").python
        with open(os.path.join(tmp, "market_beta.hpp"), "w", encoding="utf-8") as f:
            f.write(cpp_code)
        cpp_main = r'''
#include <chrono>
#include <cstdint>
#include <cstdio>
#include <fstream>
#include <string>
#include <vector>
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

int main() {
  std::ifstream in("mb_in.bin", std::ios::binary);
  auto mid = read_p(in);
  auto index = read_s(in);
  double times[3];
  hitherto_gen::Output out;
  for (int i = 0; i < 3; ++i) {
    auto t0 = std::chrono::steady_clock::now();
    out = hitherto_gen::run(mid, index);
    auto t1 = std::chrono::steady_clock::now();
    times[i] = std::chrono::duration<double>(t1 - t0).count();
  }
  std::printf("CPP_TIMES %.6f %.6f %.6f\n", times[0], times[1], times[2]);
  std::ofstream wf("mb_cpp_out.bin", std::ios::binary);
  write_p(wf, out.exposure);
  write_p(wf, out.residual);
  write_p(wf, out.fit);
  write_p(wf, out.fwd_ret);
  return 0;
}
'''
        with open(os.path.join(tmp, "cpp_main.cpp"), "w", encoding="utf-8") as f:
            f.write(cpp_main)
        subprocess.run(
            [CXX, "-std=c++20", "-O3", "-ffp-contract=off", "-Wall", "-Wextra", "-Werror",
             "-I", os.path.join(ROOT, "runtime"), "-I", tmp,
             os.path.join(tmp, "cpp_main.cpp"), "-o", os.path.join(tmp, "cpp_main")],
            check=True,
        )
        p_cpp = subprocess.run([os.path.join(tmp, "cpp_main")], cwd=tmp, check=True, capture_output=True, text=True)
        cpp_times = [float(x) for x in p_cpp.stdout.strip().split()[1:]]
        cpp_panels = {}
        with open(os.path.join(tmp, "mb_cpp_out.bin"), "rb") as f:
            for name in names:
                cpp_panels[name] = read_panel_bin(f)
        cpp_rows, cpp_non_nan, cpp_nan_d, cpp_bit_d = compare_panels("cpp", pd_all, cpp_panels, names)
        print(
            f"C++20 (-O3 -ffp-contract=off) 3 runs: {[round(x, 6) for x in cpp_times]} -> "
            f"best={min(cpp_times):.4f}s, median={sorted(cpp_times)[1]:.4f}s | rows={cpp_rows:,} "
            f"(non-NaN={cpp_non_nan:,}), nan_diffs={cpp_nan_d}, bit_diffs={cpp_bit_d}"
        )
    if rs_nan_d or rs_bit_d or cpp_nan_d or cpp_bit_d:
        print("Rust or C++ differs from pandas on the real day")
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
