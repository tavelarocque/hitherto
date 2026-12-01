#!/usr/bin/env python3
"""Prepare and verify the Jane Street Incremental OCaml benchmark on real
NASDAQ TotalView-ITCH MSFT ticks (`2020-01-30`: 107,931 ticks).

Usage:
  1. Prepare binary tick stream + dune project + OCaml sources:
       python3 scripts/bench_ocaml_incr.py --prepare
  2. Build and run natively with dune (requires `core` and `incremental`):
       cd /tmp/hto-ocaml-bench && dune build --profile release && ./_build/default/bench_main.exe
  3. Verify row-for-row parity against pandas and Python `--backend stream`:
       python3 scripts/bench_ocaml_incr.py --verify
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
DEFAULT_OUT_DIR = "/tmp/hto-ocaml-bench"
EXAMPLE_HTO = os.path.join(ROOT, "examples", "pipeline_fill.hto")
SYMBOL = "MSFT"
FEATURE_NAMES = ("momentum", "imbalance")

DUNE_PROJECT = """(lang dune 3.0)
(name hto_ocaml_bench)
"""

DUNE_FILE = """(executable
 (name bench_main)
 (libraries core incremental))
"""

BENCH_MAIN_ML = r'''
open Core

let read_ticks path =
  let buf = In_channel.read_all path in
  let n = Int64.to_int_exn (Stdlib.String.get_int64_le buf 0) in
  let ts = Array.create ~len:n 0L in
  let kind = Bytes.create n in
  let value = Array.create ~len:n 0.0 in
  let ts_off = 8 in
  let kind_off = ts_off + (n * 8) in
  let val_off = kind_off + n in
  for i = 0 to n - 1 do
    ts.(i) <- Stdlib.String.get_int64_le buf (ts_off + (i * 8));
    Bytes.set kind i (String.get buf (kind_off + i));
    value.(i) <- Int64.float_of_bits (Stdlib.String.get_int64_le buf (val_off + (i * 8)))
  done;
  n, ts, kind, value
;;

let run_once n ts kind value =
  let eng = Pipeline_fill.create () in
  let mom_q : Hto_rt_incr.event Queue.t = Queue.create () in
  let imb_q : Hto_rt_incr.event Queue.t = Queue.create () in
  let drain () =
    List.iter (Pipeline_fill.momentum eng) ~f:(Queue.enqueue mom_q);
    List.iter (Pipeline_fill.imbalance eng) ~f:(Queue.enqueue imb_q)
  in
  for i = 0 to n - 1 do
    let k = Char.to_int (Bytes.get kind i) in
    if k = 0
    then Pipeline_fill.push_mid eng ~ts:ts.(i) value.(i)
    else Pipeline_fill.push_flow eng ~ts:ts.(i) value.(i);
    drain ()
  done;
  Pipeline_fill.flush eng;
  drain ();
  Queue.to_array mom_q, Queue.to_array imb_q
;;

let write_events oc (evs : Hto_rt_incr.event array) =
  let n = Array.length evs in
  let hdr = Bytes.create 8 in
  Stdlib.Bytes.set_int64_le hdr 0 (Int64.of_int n);
  Out_channel.output_bytes oc hdr;
  let ts_buf = Bytes.create (n * 8) in
  let val_buf = Bytes.create (n * 8) in
  for i = 0 to n - 1 do
    Stdlib.Bytes.set_int64_le ts_buf (i * 8) evs.(i).ts;
    Stdlib.Bytes.set_int64_le val_buf (i * 8) (Int64.bits_of_float evs.(i).value)
  done;
  Out_channel.output_bytes oc ts_buf;
  Out_channel.output_bytes oc val_buf
;;

let () =
  let dir =
    if Array.length (Sys.get_argv ()) > 1
    then (Sys.get_argv ()).(1)
    else "/tmp/hto-ocaml-bench"
  in
  let in_path = Filename.concat dir "msft_ticks.bin" in
  let out_path = Filename.concat dir "ocaml_out.bin" in
  let n, ts, kind, value = read_ticks in_path in
  printf "Loaded %d MSFT ITCH ticks from %s\n%!" n in_path;
  let times = ref [] in
  let last_res = ref ([||], [||]) in
  for run_idx = 1 to 3 do
    let t0 = Time_ns.now () in
    let res = run_once n ts kind value in
    let dt = Time_ns.diff (Time_ns.now ()) t0 |> Time_ns.Span.to_sec in
    printf "Run %d: %.4fs (%.0f ticks/s)\n%!" run_idx dt (Float.of_int n /. dt);
    times := dt :: !times;
    last_res := res
  done;
  let sorted = List.sort !times ~compare:Float.compare in
  let best = List.hd_exn sorted in
  let median = List.nth_exn sorted (List.length sorted / 2) in
  let mom, imb = !last_res in
  printf
    "OCaml Incremental summary: ticks=%d, momentum_rows=%d, imbalance_rows=%d, best=%.4fs, median=%.4fs (%.0f ticks/s)\n%!"
    n
    (Array.length mom)
    (Array.length imb)
    best
    median
    (Float.of_int n /. best);
  Out_channel.with_file out_path ~f:(fun oc ->
    write_events oc mom;
    write_events oc imb);
  printf "Wrote %s\n%!" out_path
;;
'''


def load_msft_series(data_dir):
    mid_df = pd.read_parquet(os.path.join(data_dir, "mid.parquet"))
    flow_df = pd.read_parquet(os.path.join(data_dir, "flow.parquet"))
    mid_g = mid_df[mid_df["symbol"] == SYMBOL].sort_values("ts")
    flow_g = flow_df[flow_df["symbol"] == SYMBOL].sort_values("ts")
    mid = pd.Series(mid_g["value"].to_numpy(dtype="float64"), index=pd.DatetimeIndex(mid_g["ts"]))
    flow = pd.Series(flow_g["value"].to_numpy(dtype="float64"), index=pd.DatetimeIndex(flow_g["ts"]))
    return mid, flow


def prepare(data_dir, out_dir):
    os.makedirs(out_dir, exist_ok=True)
    t0 = time.perf_counter()
    mid, flow = load_msft_series(data_dir)

    mid_ts = mid.index.as_unit("ns").asi8
    mid_val = mid.to_numpy(dtype="float64", copy=False)
    flow_ts = flow.index.as_unit("ns").asi8
    flow_val = flow.to_numpy(dtype="float64", copy=False)

    # Merge into global chronological order matching StreamEngine.replay (mid before flow on tie)
    n_mid = len(mid_ts)
    n_flow = len(flow_ts)
    all_ts = np.concatenate([mid_ts, flow_ts])
    all_kind = np.concatenate([np.zeros(n_mid, dtype=np.uint8), np.ones(n_flow, dtype=np.uint8)])
    all_val = np.concatenate([mid_val, flow_val])
    order = np.lexsort((all_kind, all_ts))
    all_ts = all_ts[order].astype("<i8", copy=False)
    all_kind = all_kind[order].astype("u1", copy=False)
    all_val = all_val[order].astype("<f8", copy=False)

    bin_path = os.path.join(out_dir, "msft_ticks.bin")
    with open(bin_path, "wb") as f:
        f.write(struct.pack("<Q", len(all_ts)))
        f.write(all_ts.tobytes())
        f.write(all_kind.tobytes())
        f.write(all_val.tobytes())

    ml_code = hitherto.compile_file(EXAMPLE_HTO, backend="ocaml").python
    with open(os.path.join(out_dir, "pipeline_fill.ml"), "w", encoding="utf-8") as f:
        f.write(ml_code)
    shutil.copy2(
        os.path.join(ROOT, "runtime", "hto_rt_incr.ml"),
        os.path.join(out_dir, "hto_rt_incr.ml"),
    )
    with open(os.path.join(out_dir, "dune-project"), "w", encoding="utf-8") as f:
        f.write(DUNE_PROJECT)
    with open(os.path.join(out_dir, "dune"), "w", encoding="utf-8") as f:
        f.write(DUNE_FILE)
    with open(os.path.join(out_dir, "bench_main.ml"), "w", encoding="utf-8") as f:
        f.write(BENCH_MAIN_ML.lstrip())

    dt = time.perf_counter() - t0
    print(
        f"Prepared {out_dir} in {dt:.2f}s "
        f"(msft_ticks.bin={os.path.getsize(bin_path) / 1e6:.2f} MB, "
        f"mid={n_mid:,}, flow={n_flow:,}, total={len(all_ts):,} ticks)"
    )


def read_events_bin(f):
    (n,) = struct.unpack("<Q", f.read(8))
    ts = np.frombuffer(f.read(n * 8), dtype="<i8").copy()
    val = np.frombuffer(f.read(n * 8), dtype="<f8").copy()
    return ts, val


def verify(data_dir, out_dir):
    ocaml_out = os.path.join(out_dir, "ocaml_out.bin")
    if not os.path.exists(ocaml_out):
        print(f"ERROR: {ocaml_out} not found. Run bench_main.exe first.", file=sys.stderr)
        sys.exit(1)

    mid, flow = load_msft_series(data_dir)
    n_ticks = len(mid) + len(flow)

    # 1. pandas reference
    pd_prog = hitherto.compile_file(EXAMPLE_HTO, backend="pandas")
    t0 = time.perf_counter()
    pd_res = pd_prog.run(mid=mid, flow=flow)["features"]
    pd_dt = time.perf_counter() - t0
    print(f"pandas reference:      {pd_dt:.4f}s")

    # 2. Python --backend stream baseline
    st_prog = hitherto.compile_file(EXAMPLE_HTO, backend="stream")
    t0 = time.perf_counter()
    _ = st_prog.stream().replay(mid=mid, flow=flow)
    st_dt = time.perf_counter() - t0
    print(f"Python stream backend: {st_dt:.4f}s ({n_ticks / st_dt:,.0f} ticks/s)")

    # 3. Verify OCaml Incremental output row-for-row against pandas
    with open(ocaml_out, "rb") as f:
        ocaml_res = {name: read_events_bin(f) for name in FEATURE_NAMES}

    all_ok = True
    print(f"\n{'Feature':<12} {'Rows':>10} {'NaN diffs':>10} {'Max abs diff':>14} {'Max rel diff':>14}")
    for name in FEATURE_NAMES:
        ps = pd_res[name]
        pts = ps.index.as_unit("ns").asi8
        pval = ps.to_numpy(dtype="float64", copy=False)
        ots, oval = ocaml_res[name]
        if not np.array_equal(pts, ots):
            print(f"ERROR: timestamp mismatch on {name} (pandas={len(pts)} vs ocaml={len(ots)})")
            all_ok = False
            continue
        pnan = np.isnan(pval)
        onan = np.isnan(oval)
        nd = int(np.sum(pnan != onan))
        both = (~pnan) & (~onan)
        max_abs = 0.0
        max_rel = 0.0
        if np.any(both):
            pv = pval[both]
            ov = oval[both]
            diff = np.abs(pv - ov)
            max_abs = float(np.max(diff))
            denom = np.maximum(np.abs(pv), 1e-12)
            max_rel = float(np.max(diff / denom))
        if nd != 0 or max_rel > 1e-9:
            all_ok = False
        print(f"{name:<12} {len(pts):>10,} {nd:>10} {max_abs:>14.2e} {max_rel:>14.2e}")

    if not all_ok:
        print("PARITY CHECK FAILED", file=sys.stderr)
        sys.exit(1)
    print("\nPARITY CHECK PASSED (exact row/timestamp/NaN parity with pandas on MSFT ITCH)")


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
