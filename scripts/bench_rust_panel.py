#!/usr/bin/env python3
"""Prepare and verify the 200-stock NASDAQ TotalView-ITCH Rust vs pandas benchmark.

Usage:
  1. Prepare binary input + Rust sources:
       python3 scripts/bench_rust_panel.py --prepare
  2. Compile and run natively with rustc -O:
       rustc -O --crate-type lib /tmp/hto-rs-bench/many_stocks.rs -o /tmp/hto-rs-bench/libmany_stocks.rlib
       rustc -O /tmp/hto-rs-bench/bench_main.rs --extern many_stocks=/tmp/hto-rs-bench/libmany_stocks.rlib -o /tmp/hto-rs-bench/bench_main
       /tmp/hto-rs-bench/bench_main
  3. Verify all 31,363,813 rows bit-for-bit / numerically against pandas:
       python3 scripts/bench_rust_panel.py --verify
"""

import argparse
import os
import shutil
import struct
import sys
import time

import numpy as np
import pandas as pd

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT)
sys.path.insert(0, os.path.join(ROOT, "runtime"))

import hitherto

DEFAULT_DATA_DIR = os.path.join(ROOT, "demo", "data", "panels", "2020-01-30")
DEFAULT_OUT_DIR = "/tmp/hto-rs-bench"
EXAMPLE_HTO = os.path.join(ROOT, "examples", "many_stocks.hto")
OUTPUT_NAMES = (
    "momentum",
    "imbalance",
    "excess",
    "relative",
    "vs_market",
    "strength",
    "fwd_ret",
)

BENCH_MAIN_RS = r'''
extern crate many_stocks;

use many_stocks::hto_rt::{Panel, Stream};
use std::collections::BTreeMap;
use std::convert::TryInto;
use std::fs::File;
use std::io::{BufReader, BufWriter, Read, Write};
use std::time::Instant;

fn read_u32(r: &mut impl Read) -> u32 {
    let mut buf = [0u8; 4];
    r.read_exact(&mut buf).unwrap();
    u32::from_le_bytes(buf)
}

fn read_u64(r: &mut impl Read) -> u64 {
    let mut buf = [0u8; 8];
    r.read_exact(&mut buf).unwrap();
    u64::from_le_bytes(buf)
}

fn read_stream(r: &mut impl Read) -> Stream {
    let n = read_u64(r) as usize;
    let mut ts_bytes = vec![0u8; n * 8];
    r.read_exact(&mut ts_bytes).unwrap();
    let mut ts = Vec::with_capacity(n);
    for chunk in ts_bytes.chunks_exact(8) {
        ts.push(i64::from_le_bytes(chunk.try_into().unwrap()));
    }
    let mut val_bytes = vec![0u8; n * 8];
    r.read_exact(&mut val_bytes).unwrap();
    let mut val = Vec::with_capacity(n);
    for chunk in val_bytes.chunks_exact(8) {
        val.push(f64::from_le_bytes(chunk.try_into().unwrap()));
    }
    Stream::from_vecs(ts, val)
}

fn read_panel(r: &mut impl Read) -> Panel {
    let n_syms = read_u32(r) as usize;
    let mut panel = BTreeMap::new();
    for _ in 0..n_syms {
        let slen = read_u32(r) as usize;
        let mut sbuf = vec![0u8; slen];
        r.read_exact(&mut sbuf).unwrap();
        let sym = String::from_utf8(sbuf).unwrap();
        let stream = read_stream(r);
        panel.insert(sym, stream);
    }
    panel
}

fn write_panel(w: &mut impl Write, p: &Panel) {
    w.write_all(&(p.len() as u32).to_le_bytes()).unwrap();
    for (sym, s) in p {
        let sb = sym.as_bytes();
        w.write_all(&(sb.len() as u32).to_le_bytes()).unwrap();
        w.write_all(sb).unwrap();
        w.write_all(&(s.len() as u64).to_le_bytes()).unwrap();
        for &t in &s.ts {
            w.write_all(&t.to_le_bytes()).unwrap();
        }
        for &v in &s.val {
            w.write_all(&v.to_le_bytes()).unwrap();
        }
    }
}

fn panel_rows(p: &Panel) -> usize {
    p.values().map(|s| s.len()).sum()
}

fn main() {
    let dir = std::env::args().nth(1).unwrap_or_else(|| "/tmp/hto-rs-bench".to_string());
    let in_path = format!("{}/itch_200.bin", dir);
    let out_path = format!("{}/rust_out.bin", dir);

    let t_load = Instant::now();
    let f = File::open(&in_path).expect("open itch_200.bin");
    let mut r = BufReader::new(f);
    let mid = read_panel(&mut r);
    let flow = read_panel(&mut r);
    let index = read_stream(&mut r);
    let load_s = t_load.elapsed().as_secs_f64();

    println!(
        "Loaded ITCH 200-stock input in {:.3}s (mid: {} syms / {} rows, flow: {} syms / {} rows, index: {} rows)",
        load_s,
        mid.len(),
        panel_rows(&mid),
        flow.len(),
        panel_rows(&flow),
        index.len()
    );

    let mut times = Vec::new();
    let mut last_out = None;
    for run_idx in 0..3 {
        let t0 = Instant::now();
        let out = many_stocks::run(&mid, &flow, &index);
        let dt = t0.elapsed().as_secs_f64();
        println!("Run {}: {:.3}s", run_idx + 1, dt);
        times.push(dt);
        last_out = Some(out);
    }

    let out = last_out.unwrap();
    let total_rows = panel_rows(&out.momentum)
        + panel_rows(&out.imbalance)
        + panel_rows(&out.excess)
        + panel_rows(&out.relative)
        + panel_rows(&out.vs_market)
        + panel_rows(&out.strength)
        + panel_rows(&out.fwd_ret);
    let best = times.iter().cloned().fold(f64::INFINITY, f64::min);
    times.sort_by(|a, b| a.total_cmp(b));
    let median = times[times.len() / 2];
    println!(
        "Rust (-O) summary: total_output_rows={}, best={:.3}s, median={:.3}s ({:.2}M rows/s)",
        total_rows,
        best,
        median,
        (total_rows as f64) / 1e6 / best
    );

    let t_write = Instant::now();
    let wf = File::create(&out_path).expect("create rust_out.bin");
    let mut w = BufWriter::new(wf);
    write_panel(&mut w, &out.momentum);
    write_panel(&mut w, &out.imbalance);
    write_panel(&mut w, &out.excess);
    write_panel(&mut w, &out.relative);
    write_panel(&mut w, &out.vs_market);
    write_panel(&mut w, &out.strength);
    write_panel(&mut w, &out.fwd_ret);
    w.flush().unwrap();
    println!("Wrote {} in {:.3}s", out_path, t_write.elapsed().as_secs_f64());
}
'''


def _read_parquet_df(path):
    try:
        return pd.read_parquet(path)
    except ImportError:
        import polars as pl

        df = pl.read_parquet(path)
        data = {}
        for col in df.columns:
            s = df[col]
            if isinstance(s.dtype, pl.Datetime):
                ns = s.dt.epoch("ns").to_numpy()
                data[col] = pd.DatetimeIndex(ns, tz=s.dtype.time_zone)
            else:
                data[col] = s.to_numpy()
        return pd.DataFrame(data)


def load_itch_inputs(data_dir):
    mid_df = _read_parquet_df(os.path.join(data_dir, "mid.parquet"))
    flow_df = _read_parquet_df(os.path.join(data_dir, "flow.parquet"))
    idx_df = _read_parquet_df(os.path.join(data_dir, "index.parquet"))

    mid = {}
    for sym, g in mid_df.groupby("symbol", sort=True):
        g = g.sort_values("ts")
        mid[str(sym)] = pd.Series(g["value"].to_numpy(dtype="float64"), index=pd.DatetimeIndex(g["ts"]))

    flow = {}
    for sym, g in flow_df.groupby("symbol", sort=True):
        g = g.sort_values("ts")
        flow[str(sym)] = pd.Series(g["value"].to_numpy(dtype="float64"), index=pd.DatetimeIndex(g["ts"]))

    idx_df = idx_df.sort_values("ts")
    index = pd.Series(idx_df["value"].to_numpy(dtype="float64"), index=pd.DatetimeIndex(idx_df["ts"]))
    return mid, flow, index


def write_stream(f, s):
    ts = s.index.as_unit("ns").asi8.astype("<i8", copy=False)
    val = s.to_numpy(dtype="<f8", copy=False)
    f.write(struct.pack("<Q", len(ts)))
    f.write(ts.tobytes())
    f.write(val.tobytes())


def write_panel(f, p):
    keys = sorted(p.keys())
    f.write(struct.pack("<I", len(keys)))
    for k in keys:
        kb = k.encode("utf-8")
        f.write(struct.pack("<I", len(kb)))
        f.write(kb)
        write_stream(f, p[k])


def read_panel_bin(f):
    (n_syms,) = struct.unpack("<I", f.read(4))
    out = {}
    for _ in range(n_syms):
        (slen,) = struct.unpack("<I", f.read(4))
        sym = f.read(slen).decode("utf-8")
        (n,) = struct.unpack("<Q", f.read(8))
        ts = np.frombuffer(f.read(n * 8), dtype="<i8").copy()
        val = np.frombuffer(f.read(n * 8), dtype="<f8").copy()
        out[sym] = (ts, val)
    return out


def prepare(data_dir, out_dir):
    os.makedirs(out_dir, exist_ok=True)
    t0 = time.perf_counter()
    mid, flow, index = load_itch_inputs(data_dir)
    bin_path = os.path.join(out_dir, "itch_200.bin")
    with open(bin_path, "wb") as f:
        write_panel(f, mid)
        write_panel(f, flow)
        write_stream(f, index)

    rs_code = hitherto.compile_file(EXAMPLE_HTO, backend="rust").python
    with open(os.path.join(out_dir, "many_stocks.rs"), "w", encoding="utf-8") as f:
        f.write(rs_code)
    shutil.copy2(os.path.join(ROOT, "runtime", "hto_rt.rs"), os.path.join(out_dir, "hto_rt.rs"))
    with open(os.path.join(out_dir, "bench_main.rs"), "w", encoding="utf-8") as f:
        f.write(BENCH_MAIN_RS.lstrip())

    dt = time.perf_counter() - t0
    print(
        f"Prepared {out_dir} in {dt:.2f}s "
        f"(itch_200.bin={os.path.getsize(bin_path) / 1e6:.2f} MB, "
        f"mid={len(mid)} syms, flow={len(flow)} syms, index={len(index)} rows)"
    )


def verify(data_dir, out_dir):
    rust_out_path = os.path.join(out_dir, "rust_out.bin")
    if not os.path.exists(rust_out_path):
        print(f"ERROR: {rust_out_path} not found. Run bench_main first.", file=sys.stderr)
        sys.exit(1)

    mid, flow, index = load_itch_inputs(data_dir)
    prog = hitherto.compile_file(EXAMPLE_HTO)
    t0 = time.perf_counter()
    pd_res = prog.run(mid=mid, flow=flow, index=index)
    pd_time = time.perf_counter() - t0
    print(f"pandas reference run: {pd_time:.3f}s")

    with open(rust_out_path, "rb") as f:
        rust_panels = {name: read_panel_bin(f) for name in OUTPUT_NAMES}

    total_rows = 0
    total_nan_diffs = 0
    all_ok = True

    pd_panels = {}
    pd_panels.update(pd_res["features"])
    pd_panels.update(pd_res["labels"])

    bit_exact = {"momentum", "imbalance", "excess", "strength", "fwd_ret"}
    total_bit_diffs = 0
    print(f"{'Output':<12} {'Rows':>10} {'NaN diffs':>10} {'Bit diffs':>10} {'Max abs diff':>14} {'Max rel diff':>14}")
    for name in OUTPUT_NAMES:
        pd_panel = pd_panels[name]
        rs_panel = rust_panels[name]
        if sorted(pd_panel.keys()) != sorted(rs_panel.keys()):
            print(f"ERROR: symbol mismatch on {name}")
            all_ok = False
            continue
        rows = 0
        nan_diffs = 0
        bit_diffs = 0
        max_abs = 0.0
        max_rel = 0.0
        for sym in sorted(pd_panel.keys()):
            ps = pd_panel[sym]
            pts = ps.index.as_unit("ns").asi8
            pval = ps.to_numpy(dtype="float64", copy=False)
            rts, rval = rs_panel[sym]
            if not np.array_equal(pts, rts):
                print(f"ERROR: timestamp mismatch on {name}[{sym}] ({len(pts)} vs {len(rts)})")
                all_ok = False
                break
            rows += len(pts)
            pnan = np.isnan(pval)
            rnan = np.isnan(rval)
            nd = int(np.sum(pnan != rnan))
            nan_diffs += nd
            both = (~pnan) & (~rnan)
            if np.any(both):
                pv = pval[both]
                rv = rval[both]
                bit_diffs += int(np.sum(pv.view(np.uint64) != rv.view(np.uint64)))
                pinf = np.isinf(pv)
                rinf = np.isinf(rv)
                if not np.array_equal(pinf, rinf) or not np.array_equal(np.sign(pv[pinf]), np.sign(rv[rinf])):
                    print(f"ERROR: inf mismatch on {name}[{sym}]")
                    all_ok = False
                    break
                fin = (~pinf) & (~rinf)
                if np.any(fin):
                    diff = np.abs(pv[fin] - rv[fin])
                    ma = float(np.max(diff))
                    denom = np.maximum(np.abs(pv[fin]), 1e-12)
                    mr = float(np.max(diff / denom))
                    if ma > max_abs:
                        max_abs = ma
                    if mr > max_rel:
                        max_rel = mr
        total_rows += rows
        total_nan_diffs += nan_diffs
        total_bit_diffs += bit_diffs
        if nan_diffs != 0:
            all_ok = False
        if name in bit_exact:
            if bit_diffs != 0:
                all_ok = False
        elif max_rel > 1e-12:
            all_ok = False
        print(f"{name:<12} {rows:>10,} {nan_diffs:>10} {bit_diffs:>10} {max_abs:>14.2e} {max_rel:>14.2e}")

    print(f"TOTAL        {total_rows:>10,} {total_nan_diffs:>10} {total_bit_diffs:>10}")
    if not all_ok:
        print("PARITY CHECK FAILED", file=sys.stderr)
        sys.exit(1)
    print(f"PARITY CHECK PASSED (exact row/timestamp/NaN parity across all {total_rows:,} rows; {total_bit_diffs} total bit diffs)")


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--prepare", action="store_true")
    ap.add_argument("--verify", action="store_true")
    ap.add_argument("--data-dir", default=DEFAULT_DATA_DIR)
    ap.add_argument("--out-dir", default=DEFAULT_OUT_DIR)
    args = ap.parse_args()
    if args.prepare:
        prepare(args.data_dir, args.out_dir)
    if args.verify:
        verify(args.data_dir, args.out_dir)
    if not args.prepare and not args.verify:
        ap.print_help()


if __name__ == "__main__":
    main()
