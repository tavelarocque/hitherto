#!/usr/bin/env python3
"""Native check of the OCaml `Incremental` backend on panels and on a stream.

The OCaml build needs `core` and `incremental` (opam), so this runs in three
steps on a machine that has them:

  1. python3 scripts/check_ocaml_panels.py --prepare
       writes invented data, the generated modules, the runtime and a dune
       project to /tmp/hto-ocaml-panels
  2. cd /tmp/hto-ocaml-panels && dune build --profile release && ./_build/default/panel_main.exe .
       replays every row in time order, one stabilization per row, and writes
       what each feature emitted
  3. python3 scripts/check_ocaml_panels.py --verify
       compares that, symbol by symbol and row by row, with the pandas backend
       and with the Python streaming backend

`examples/many_stocks.hto` covers panels, `present`, `top`, `across` (mean,
demean, rank), a stream beside a panel, and bars that run on to the end of
the sample. The symbols start and stop at different times. `pipeline_fill.hto`
is replayed as well, since the stream operators were rewritten as steps.

`--selftest` writes the Python streaming backend's output in the OCaml
format and verifies that, which checks this script without OCaml.
"""

import argparse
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

OUT_DIR = "/tmp/hto-ocaml-panels"
MANY = os.path.join(ROOT, "examples", "many_stocks.hto")
FILL = os.path.join(ROOT, "examples", "pipeline_fill.hto")
BETA = os.path.join(ROOT, "examples", "market_beta.hto")
BETA_LAG = os.path.join(ROOT, "examples", "market_beta_lagged.hto")
MANY_FEATURES = ("momentum", "imbalance", "excess", "relative", "vs_market", "strength")
FILL_FEATURES = ("momentum", "imbalance")
BETA_FEATURES = ("exposure", "residual", "fit")
BETA_LAG_FEATURES = ("exposure", "same")
PAIRED_STREAM_FEATURES = ("cov10", "corr10", "beta10", "cov5_4", "corr5_4", "beta5_4", "cov5_1", "self_ab", "clip_x")
PAIRED_PANEL_FEATURES = ("pp_cov", "pp_corr", "pp_beta", "sp_beta", "sp_corr", "self_pp", "self_mul", "clip_p")
TOL = 1e-9

PAIRED_STREAM_SRC = """\
input a : Stream[event, lag 0ms]
input b : Stream[event, lag 0ms]
feature cov10   = paired(a, b, 10s, trailing, cov)
feature corr10  = paired(a, b, 10s, trailing, corr)
feature beta10  = paired(a, b, 10s, trailing, beta)
feature cov5_4  = paired(a, b, 5s, trailing, cov, 4)
feature corr5_4 = paired(a, b, 5s, trailing, corr, 4)
feature beta5_4 = paired(a, b, 5s, trailing, beta, 4)
feature cov5_1  = paired(a, b, 5s, trailing, cov, 1)
feature self_ab = a * a + fill(b, b) + paired(a, a, 5s, trailing, cov, 2)
feature clip_x  = clip(a, 5.0, 3.0)
"""

PAIRED_PANEL_SRC = """\
input p1  : Panel[event, lag 0ms]
input p2  : Panel[event, lag 0ms]
input idx : Stream[event, lag 0ms]
feature pp_cov  = paired(p1, p2, 10s, trailing, cov)
feature pp_corr = paired(p1, p2, 10s, trailing, corr, 3)
feature pp_beta = paired(p1, p2, 10s, trailing, beta)
feature sp_beta = paired(idx, p1, 10s, trailing, beta)
feature sp_corr = paired(idx, p1, 10s, trailing, corr)
feature self_pp = paired(p1, p1, 10s, trailing, cov)
feature self_mul = p1 * p1 - fill(p2, p2)
feature clip_p = clip(p1, 10000.0, 9999.9995)
"""

DUNE_PROJECT = "(lang dune 3.0)\n(name hto_ocaml_panels)\n"
DUNE = "(executable\n (name panel_main)\n (libraries core incremental))\n"

MAIN_ML = r'''
open Core

(* events.bin: u64 count, then per row: i64 ts, u8 input, u16 symbol length,
   symbol, f64 value. Inputs: 0 mid, 1 flow, 2 index. *)
let replay_many dir =
  let buf = In_channel.read_all (dir ^/ "many_events.bin") in
  let pos = ref 0 in
  let i64 () =
    let v = Stdlib.String.get_int64_le buf !pos in
    pos := !pos + 8;
    v
  in
  let n = Int64.to_int_exn (i64 ()) in
  let eng = Many_stocks.create () in
  let features =
    [ "momentum", Many_stocks.momentum
    ; "imbalance", Many_stocks.imbalance
    ; "excess", Many_stocks.excess
    ; "relative", Many_stocks.relative
    ; "vs_market", Many_stocks.vs_market
    ; "strength", Many_stocks.strength
    ]
  in
  let queues = List.map features ~f:(fun (name, get) -> name, get, Queue.create ()) in
  let drain () =
    List.iter queues ~f:(fun (_, get, q) -> List.iter (get eng) ~f:(Queue.enqueue q))
  in
  let t0 = Time_ns.now () in
  for _ = 1 to n do
    let ts = i64 () in
    let input = Char.to_int (String.get buf !pos) in
    pos := !pos + 1;
    let len = Stdlib.String.get_uint16_le buf !pos in
    pos := !pos + 2;
    let sym = String.sub buf ~pos:!pos ~len in
    pos := !pos + len;
    let value = Int64.float_of_bits (i64 ()) in
    (match input with
     | 0 -> Many_stocks.push_mid eng ~sym ~ts value
     | 1 -> Many_stocks.push_flow eng ~sym ~ts value
     | _ -> Many_stocks.push_index eng ~ts value);
    drain ()
  done;
  Many_stocks.flush eng;
  drain ();
  let secs = Time_ns.Span.to_sec (Time_ns.diff (Time_ns.now ()) t0) in
  printf "many_stocks: %d rows in %.4fs (%.0f rows/s)\n%!" n secs (Float.of_int n /. secs);
  let out = Stdlib.Buffer.create 65536 in
  List.iter queues ~f:(fun (_, _, q) ->
    Stdlib.Buffer.add_int64_le out (Int64.of_int (Queue.length q));
    Queue.iter q ~f:(fun (sym, (e : Hto_rt_incr.event)) ->
      Stdlib.Buffer.add_uint16_le out (String.length sym);
      Stdlib.Buffer.add_string out sym;
      Stdlib.Buffer.add_int64_le out e.ts;
      Stdlib.Buffer.add_int64_le out (Int64.bits_of_float e.value)));
  Out_channel.write_all (dir ^/ "many_out.bin") ~data:(Stdlib.Buffer.contents out)
;;

(* fill_events.bin: u64 count, then per row: i64 ts, u8 input (0 mid, 1 flow), f64 value. *)
let replay_fill dir =
  let buf = In_channel.read_all (dir ^/ "fill_events.bin") in
  let pos = ref 0 in
  let i64 () =
    let v = Stdlib.String.get_int64_le buf !pos in
    pos := !pos + 8;
    v
  in
  let n = Int64.to_int_exn (i64 ()) in
  let eng = Pipeline_fill.create () in
  let mom = Queue.create () in
  let imb = Queue.create () in
  let drain () =
    List.iter (Pipeline_fill.momentum eng) ~f:(Queue.enqueue mom);
    List.iter (Pipeline_fill.imbalance eng) ~f:(Queue.enqueue imb)
  in
  for _ = 1 to n do
    let ts = i64 () in
    let input = Char.to_int (String.get buf !pos) in
    pos := !pos + 1;
    let value = Int64.float_of_bits (i64 ()) in
    if input = 0
    then Pipeline_fill.push_mid eng ~ts value
    else Pipeline_fill.push_flow eng ~ts value;
    drain ()
  done;
  Pipeline_fill.flush eng;
  drain ();
  let out = Stdlib.Buffer.create 65536 in
  List.iter [ mom; imb ] ~f:(fun q ->
    Stdlib.Buffer.add_int64_le out (Int64.of_int (Queue.length q));
    Queue.iter q ~f:(fun (e : Hto_rt_incr.event) ->
      Stdlib.Buffer.add_uint16_le out 0;
      Stdlib.Buffer.add_int64_le out e.ts;
      Stdlib.Buffer.add_int64_le out (Int64.bits_of_float e.value)));
  Out_channel.write_all (dir ^/ "fill_out.bin") ~data:(Stdlib.Buffer.contents out);
  printf "pipeline_fill: %d rows\n%!" n
;;

let write_panel_out path queues =
  let out = Stdlib.Buffer.create 65536 in
  List.iter queues ~f:(fun (_, _, q) ->
    Stdlib.Buffer.add_int64_le out (Int64.of_int (Queue.length q));
    Queue.iter q ~f:(fun (sym, (e : Hto_rt_incr.event)) ->
      Stdlib.Buffer.add_uint16_le out (String.length sym);
      Stdlib.Buffer.add_string out sym;
      Stdlib.Buffer.add_int64_le out e.ts;
      Stdlib.Buffer.add_int64_le out (Int64.bits_of_float e.value)));
  Out_channel.write_all path ~data:(Stdlib.Buffer.contents out)
;;

let replay_beta dir =
  let buf = In_channel.read_all (dir ^/ "beta_events.bin") in
  let pos = ref 0 in
  let i64 () =
    let v = Stdlib.String.get_int64_le buf !pos in
    pos := !pos + 8;
    v
  in
  let n = Int64.to_int_exn (i64 ()) in
  let eng1 = Market_beta.create () in
  let eng2 = Market_beta_lagged.create () in
  let q1 =
    [ "exposure", Market_beta.exposure, Queue.create ()
    ; "residual", Market_beta.residual, Queue.create ()
    ; "fit", Market_beta.fit, Queue.create ()
    ]
  in
  let q2 =
    [ "exposure", Market_beta_lagged.exposure, Queue.create ()
    ; "same", Market_beta_lagged.same, Queue.create ()
    ]
  in
  let drain1 () =
    List.iter q1 ~f:(fun (_, get, q) -> List.iter (get eng1) ~f:(Queue.enqueue q))
  in
  let drain2 () =
    List.iter q2 ~f:(fun (_, get, q) -> List.iter (get eng2) ~f:(Queue.enqueue q))
  in
  for _ = 1 to n do
    let ts = i64 () in
    let input = Char.to_int (String.get buf !pos) in
    pos := !pos + 1;
    let len = Stdlib.String.get_uint16_le buf !pos in
    pos := !pos + 2;
    let sym = String.sub buf ~pos:!pos ~len in
    pos := !pos + len;
    let value = Int64.float_of_bits (i64 ()) in
    (match input with
     | 0 ->
       Market_beta.push_mid eng1 ~sym ~ts value;
       Market_beta_lagged.push_mid eng2 ~sym ~ts value
     | _ ->
       Market_beta.push_index eng1 ~ts value;
       Market_beta_lagged.push_index eng2 ~ts value);
    drain1 ();
    drain2 ()
  done;
  Market_beta.flush eng1;
  drain1 ();
  Market_beta_lagged.flush eng2;
  drain2 ();
  write_panel_out (dir ^/ "beta_out.bin") q1;
  write_panel_out (dir ^/ "beta_lag_out.bin") q2;
  printf "market_beta + market_beta_lagged: %d rows\n%!" n
;;

let replay_paired_stream dir in_name out_name =
  let buf = In_channel.read_all (dir ^/ in_name) in
  let pos = ref 0 in
  let i64 () =
    let v = Stdlib.String.get_int64_le buf !pos in
    pos := !pos + 8;
    v
  in
  let n = Int64.to_int_exn (i64 ()) in
  let eng = Paired_stream.create () in
  let queues =
    [ Paired_stream.cov10, Queue.create ()
    ; Paired_stream.corr10, Queue.create ()
    ; Paired_stream.beta10, Queue.create ()
    ; Paired_stream.cov5_4, Queue.create ()
    ; Paired_stream.corr5_4, Queue.create ()
    ; Paired_stream.beta5_4, Queue.create ()
    ; Paired_stream.cov5_1, Queue.create ()
    ; Paired_stream.self_ab, Queue.create ()
    ; Paired_stream.clip_x, Queue.create ()
    ]
  in
  let drain () =
    List.iter queues ~f:(fun (get, q) -> List.iter (get eng) ~f:(Queue.enqueue q))
  in
  for _ = 1 to n do
    let ts = i64 () in
    let input = Char.to_int (String.get buf !pos) in
    pos := !pos + 1;
    let value = Int64.float_of_bits (i64 ()) in
    if input = 0
    then Paired_stream.push_a eng ~ts value
    else Paired_stream.push_b eng ~ts value;
    drain ()
  done;
  Paired_stream.flush eng;
  drain ();
  let out = Stdlib.Buffer.create 65536 in
  List.iter queues ~f:(fun (_, q) ->
    Stdlib.Buffer.add_int64_le out (Int64.of_int (Queue.length q));
    Queue.iter q ~f:(fun (e : Hto_rt_incr.event) ->
      Stdlib.Buffer.add_uint16_le out 0;
      Stdlib.Buffer.add_int64_le out e.ts;
      Stdlib.Buffer.add_int64_le out (Int64.bits_of_float e.value)));
  Out_channel.write_all (dir ^/ out_name) ~data:(Stdlib.Buffer.contents out);
  printf "%s: %d rows\n%!" in_name n
;;

let replay_paired_panel dir =
  let buf = In_channel.read_all (dir ^/ "paired_panel_events.bin") in
  let pos = ref 0 in
  let i64 () =
    let v = Stdlib.String.get_int64_le buf !pos in
    pos := !pos + 8;
    v
  in
  let n = Int64.to_int_exn (i64 ()) in
  let eng = Paired_panel.create () in
  let queues =
    [ "pp_cov", Paired_panel.pp_cov, Queue.create ()
    ; "pp_corr", Paired_panel.pp_corr, Queue.create ()
    ; "pp_beta", Paired_panel.pp_beta, Queue.create ()
    ; "sp_beta", Paired_panel.sp_beta, Queue.create ()
    ; "sp_corr", Paired_panel.sp_corr, Queue.create ()
    ; "self_pp", Paired_panel.self_pp, Queue.create ()
    ; "self_mul", Paired_panel.self_mul, Queue.create ()
    ; "clip_p", Paired_panel.clip_p, Queue.create ()
    ]
  in
  let drain () =
    List.iter queues ~f:(fun (_, get, q) -> List.iter (get eng) ~f:(Queue.enqueue q))
  in
  for _ = 1 to n do
    let ts = i64 () in
    let input = Char.to_int (String.get buf !pos) in
    pos := !pos + 1;
    let len = Stdlib.String.get_uint16_le buf !pos in
    pos := !pos + 2;
    let sym = String.sub buf ~pos:!pos ~len in
    pos := !pos + len;
    let value = Int64.float_of_bits (i64 ()) in
    (match input with
     | 0 -> Paired_panel.push_p1 eng ~sym ~ts value
     | 1 -> Paired_panel.push_p2 eng ~sym ~ts value
     | _ -> Paired_panel.push_idx eng ~ts value);
    drain ()
  done;
  Paired_panel.flush eng;
  drain ();
  write_panel_out (dir ^/ "paired_panel_out.bin") queues;
  printf "paired_panel: %d rows\n%!" n
;;

let () =
  let argv = Sys.get_argv () in
  let dir = if Array.length argv > 1 then argv.(1) else "." in
  replay_many dir;
  replay_fill dir;
  replay_beta dir;
  replay_paired_stream dir "paired_hi_events.bin" "paired_hi_out.bin";
  replay_paired_stream dir "paired_edge_events.bin" "paired_edge_out.bin";
  replay_paired_panel dir
;;
'''


def invented_panel(seed=7):
    """Six symbols that start at different times, two that stop early, one
    sparse, and an index stream. Timestamps are nanoseconds."""
    rng = np.random.default_rng(seed)
    base = pd.Timestamp("2020-01-30 09:30:00")
    plan = {  # symbol: (start offset s, rows, keep only rows before this many s or None)
        "AAPL": (0, 260, None),
        "AMD": (3, 240, 150),
        "META": (40, 200, None),
        "MSFT": (1, 250, None),
        "NVDA": (12, 230, 90),
        "TSLA": (5, 60, None),
    }
    mid, flow = {}, {}
    for i, (sym, (start, rows, stop)) in enumerate(sorted(plan.items())):
        def times(scale):
            ns = start * 1_000_000_000 + np.cumsum(rng.integers(150_000_000, scale, size=rows))
            if stop is not None:
                ns = ns[ns < stop * 1_000_000_000]
            return base + pd.to_timedelta(ns, unit="ns")
        tm = times(1_400_000_000)
        tf = times(2_000_000_000)
        mid[sym] = pd.Series(40.0 + 15.0 * i + np.cumsum(rng.normal(0, 0.05, size=len(tm))), index=tm)
        flow[sym] = pd.Series(rng.choice([-200.0, -100.0, 50.0, 100.0, 300.0], size=len(tf)), index=tf)
    ti = base + pd.to_timedelta(np.cumsum(rng.integers(300_000_000, 900_000_000, size=420)), unit="ns")
    index = pd.Series(300.0 + np.cumsum(rng.normal(0, 0.02, size=len(ti))), index=ti)
    return mid, flow, index


def invented_stream(seed=42):
    rng = np.random.default_rng(seed)
    base = pd.Timestamp("2020-01-30 09:30:00")
    tm = base + pd.to_timedelta(np.cumsum(rng.integers(50_000_000, 800_000_000, size=900)), unit="ns")
    tf = base + pd.to_timedelta(np.cumsum(rng.integers(30_000_000, 600_000_000, size=1000)), unit="ns")
    mid = pd.Series(100.0 + np.cumsum(rng.normal(0.0, 0.05, size=len(tm))), index=tm)
    flow = pd.Series(rng.choice([-100.0, -50.0, 50.0, 100.0, 200.0], size=len(tf)), index=tf)
    return mid, flow


def ns(index):
    return index.as_unit("ns").asi8


def ordered_many(mid, flow, index):
    """Rows in the order StreamEngine.replay pushes them: by time, and on a tie
    the stream first, then mid, then flow, each panel's symbols sorted."""
    rows, seq = [], 0
    for t, v in zip(ns(index.index).tolist(), index.to_numpy(dtype="float64").tolist()):
        rows.append((t, seq, 2, "", v))
        seq += 1
    for code, panel in ((0, mid), (1, flow)):
        for sym in sorted(panel):
            s = panel[sym]
            for t, v in zip(ns(s.index).tolist(), s.to_numpy(dtype="float64").tolist()):
                rows.append((t, seq, code, sym, v))
                seq += 1
    rows.sort(key=lambda r: (r[0], r[1]))
    return rows


def ordered_fill(mid, flow):
    rows, seq = [], 0
    for code, s in ((0, mid), (1, flow)):
        for t, v in zip(ns(s.index).tolist(), s.to_numpy(dtype="float64").tolist()):
            rows.append((t, seq, code, v))
            seq += 1
    rows.sort(key=lambda r: (r[0], r[1]))
    return rows


def invented_beta_panel(seed=77):
    """Six symbols over ~90 minutes starting and stopping at different times,
    beside an index stream, so 60-minute windows with min_count=30 populate."""
    rng = np.random.default_rng(seed)
    base = pd.Timestamp("2020-01-30 09:30:00")
    ti = base + pd.to_timedelta(np.cumsum(rng.integers(5_000_000_000, 25_000_000_000, size=360)), unit="ns")
    index = pd.Series(300.0 * np.exp(np.cumsum(rng.normal(0.0, 0.001, size=len(ti)))), index=ti)
    plan = {
        "AAPL": (0, 320, None, 1.2),
        "AMD": (120, 240, 3600, 1.5),
        "META": (600, 220, None, 0.9),
        "MSFT": (30, 300, None, 1.0),
        "NVDA": (300, 150, 2700, 1.4),
        "TSLA": (60, 40, None, 0.5),
    }
    mid = {}
    for sym, (start_s, count, stop_s, beta_true) in sorted(plan.items()):
        ns_arr = start_s * 1_000_000_000 + np.cumsum(rng.integers(5_000_000_000, 30_000_000_000, size=count))
        if stop_s is not None:
            ns_arr = ns_arr[ns_arr < stop_s * 1_000_000_000]
        ts_sym = base + pd.to_timedelta(ns_arr, unit="ns")
        idx_at = index.reindex(ts_sym, method="ffill").bfill().to_numpy()
        log_idx = np.log(idx_at / idx_at[0])
        px = 100.0 * np.exp(beta_true * log_idx + np.cumsum(rng.normal(0.0, 0.0005, size=len(ts_sym))))
        mid[sym] = pd.Series(px, index=ts_sym)
    return mid, index


def invented_paired_streams(seed=2026):
    """High-level (10,000 + spread 1e-4) and edge-case (2-pair, constant, inf, pre-epoch) stream pairs."""
    rng = np.random.default_rng(seed)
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
    a_hi = pd.Series(va_all[kind < 0.82], index=all_idx[kind < 0.82])
    b_hi = pd.Series(vb_all[kind > 0.18], index=all_idx[kind > 0.18])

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

    p1 = {"AAA": a_hi.iloc[20:260], "BBB": a_hi.iloc[100:340], "ONLY1": a_hi.iloc[40:180]}
    p2 = {"AAA": b_hi.iloc[10:250], "BBB": b_hi.iloc[110:360], "ONLY2": b_hi.iloc[50:200]}
    idx_s = b_hi.iloc[:380]
    return a_hi, b_hi, a_edge, b_edge, p1, p2, idx_s


def snapped_panel(seed, grid="100ms"):
    """invented_panel(seed) with every time floored to `grid`, keeping the last
    row of each symbol at each snapped time, so that many rows of different
    symbols and inputs share a timestamp, as on a real tape."""
    mid, flow, index = invented_panel(seed)

    def snap(s):
        t = s.index.floor(grid)
        keep = ~t.duplicated(keep="last")
        return pd.Series(s.to_numpy()[keep], index=t[keep])

    return {k: snap(v) for k, v in mid.items()}, {k: snap(v) for k, v in flow.items()}, snap(index)


def ordered_beta(mid, index):
    rows, seq = [], 0
    for t, v in zip(ns(index.index).tolist(), index.to_numpy(dtype="float64").tolist()):
        rows.append((t, seq, 1, "", v))
        seq += 1
    for sym in sorted(mid):
        s = mid[sym]
        for t, v in zip(ns(s.index).tolist(), s.to_numpy(dtype="float64").tolist()):
            rows.append((t, seq, 0, sym, v))
            seq += 1
    rows.sort(key=lambda r: (r[0], r[1]))
    return rows


def write_panel_events(path, rows):
    with open(path, "wb") as f:
        f.write(struct.pack("<Q", len(rows)))
        for t, _, code, sym, v in rows:
            sb = sym.encode("utf-8")
            f.write(struct.pack("<qBH", t, code, len(sb)) + sb + struct.pack("<d", v))


def write_stream_events(path, rows):
    with open(path, "wb") as f:
        f.write(struct.pack("<Q", len(rows)))
        for t, _, code, v in rows:
            f.write(struct.pack("<qBd", t, code, v))


def prepare(out_dir):
    os.makedirs(out_dir, exist_ok=True)
    mid, flow, index = invented_panel()
    rows = ordered_many(mid, flow, index)
    write_panel_events(os.path.join(out_dir, "many_events.bin"), rows)
    smid, sflow = invented_stream()
    frows = ordered_fill(smid, sflow)
    write_stream_events(os.path.join(out_dir, "fill_events.bin"), frows)

    bmid, bindex = invented_beta_panel()
    brows = ordered_beta(bmid, bindex)
    write_panel_events(os.path.join(out_dir, "beta_events.bin"), brows)

    a_hi, b_hi, a_edge, b_edge, p1, p2, idx_s = invented_paired_streams()
    write_stream_events(os.path.join(out_dir, "paired_hi_events.bin"), ordered_fill(a_hi, b_hi))
    write_stream_events(os.path.join(out_dir, "paired_edge_events.bin"), ordered_fill(a_edge, b_edge))
    write_panel_events(os.path.join(out_dir, "paired_panel_events.bin"), ordered_many(p1, p2, idx_s))

    for path, module in (
        (MANY, "many_stocks.ml"),
        (FILL, "pipeline_fill.ml"),
        (BETA, "market_beta.ml"),
        (BETA_LAG, "market_beta_lagged.ml"),
    ):
        with open(os.path.join(out_dir, module), "w", encoding="utf-8") as f:
            f.write(hitherto.compile_file(path, backend="ocaml").python)
    for src, name, module in (
        (PAIRED_STREAM_SRC, "paired_stream.hto", "paired_stream.ml"),
        (PAIRED_PANEL_SRC, "paired_panel.hto", "paired_panel.ml"),
    ):
        with open(os.path.join(out_dir, module), "w", encoding="utf-8") as f:
            f.write(hitherto.compile(src, name=name, backend="ocaml").python)

    shutil.copy2(os.path.join(ROOT, "runtime", "hto_rt_incr.ml"), os.path.join(out_dir, "hto_rt_incr.ml"))
    for name, text in (("dune-project", DUNE_PROJECT), ("dune", DUNE), ("panel_main.ml", MAIN_ML.lstrip())):
        with open(os.path.join(out_dir, name), "w", encoding="utf-8") as f:
            f.write(text)
    print(f"Prepared {out_dir}: many_stocks {len(rows):,} rows over {len(mid)} symbols, "
          f"pipeline_fill {len(frows):,} rows, market_beta {len(brows):,} rows")
    print(f"Next: cd {out_dir} && dune build --profile release && ./_build/default/panel_main.exe .")


def read_out(path, names):
    out = {}
    with open(path, "rb") as f:
        for name in names:
            (n,) = struct.unpack("<Q", f.read(8))
            by_sym = {}
            for _ in range(n):
                (slen,) = struct.unpack("<H", f.read(2))
                sym = f.read(slen).decode("utf-8")
                t, bits = struct.unpack("<qq", f.read(16))
                by_sym.setdefault(sym, []).append((t, struct.unpack("<d", struct.pack("<q", bits))[0]))
            out[name] = by_sym
    return out


def compare(label, ref_ts, ref_val, rows):
    """None if equal within TOL, else a short reason."""
    ts = np.array([t for t, _ in rows], dtype="int64")
    val = np.array([v for _, v in rows], dtype="float64")
    if not np.array_equal(ref_ts, ts):
        return f"{label}: {len(ref_ts)} rows expected, {len(ts)} emitted"
    rn, vn = np.isnan(ref_val), np.isnan(val)
    if not np.array_equal(rn, vn):
        return f"{label}: {int(np.sum(rn != vn))} missing-value differences"
    both = ~rn
    if np.any(both):
        a, b = ref_val[both], val[both]
        if not np.array_equal(np.isinf(a), np.isinf(b)):
            return f"{label}: infinite-value differences"
        fin = ~np.isinf(a)
        if np.any(fin):
            rel = float(np.max(np.abs(a[fin] - b[fin]) / np.maximum(np.abs(a[fin]), 1e-12)))
            if rel > TOL:
                return f"{label}: max relative difference {rel:.3e}"
    return None


def check_against(kind, emitted, expected, names):
    """expected: {feature: {sym: pandas Series}}; emitted: {feature: {sym: rows}}."""
    problems, rows = [], 0
    for name in names:
        syms = sorted(set(expected[name]) | set(emitted[name]))
        for sym in syms:
            ref = expected[name].get(sym)
            ref_ts = ns(ref.index) if ref is not None else np.empty(0, dtype="int64")
            ref_val = ref.to_numpy(dtype="float64") if ref is not None else np.empty(0)
            got = emitted[name].get(sym, [])
            rows += len(got)
            why = compare(f"{kind} {name}[{sym}]", ref_ts, ref_val, got)
            if why:
                problems.append(why)
    return problems, rows


def as_rows(series):
    return list(zip(ns(series.index).tolist(), series.to_numpy(dtype="float64").tolist()))


def expected_outputs():
    mid, flow, index = invented_panel()
    many = hitherto.compile_file(MANY, backend="pandas").run(mid=mid, flow=flow, index=index)["features"]
    smid, sflow = invented_stream()
    fill = hitherto.compile_file(FILL, backend="pandas").run(mid=smid, flow=sflow)["features"]
    fill = {name: {"": fill[name]} for name in FILL_FEATURES}
    bmid, bindex = invented_beta_panel()
    beta = hitherto.compile_file(BETA, backend="pandas").run(mid=bmid, index=bindex)["features"]
    beta_lag = hitherto.compile_file(BETA_LAG, backend="pandas").run(mid=bmid, index=bindex)["features"]
    a_hi, b_hi, a_edge, b_edge, p1, p2, idx_s = invented_paired_streams()
    ps_prog = hitherto.compile(PAIRED_STREAM_SRC, name="paired_stream.hto", backend="pandas")
    ps_hi = ps_prog.run(a=a_hi, b=b_hi)["features"]
    ps_hi = {name: {"": ps_hi[name]} for name in PAIRED_STREAM_FEATURES}
    ps_edge = ps_prog.run(a=a_edge, b=b_edge)["features"]
    ps_edge = {name: {"": ps_edge[name]} for name in PAIRED_STREAM_FEATURES}
    pp_out = hitherto.compile(PAIRED_PANEL_SRC, name="paired_panel.hto", backend="pandas").run(
        p1=p1, p2=p2, idx=idx_s
    )["features"]
    stream_many = hitherto.compile_file(MANY, backend="stream").stream().replay(mid=mid, flow=flow, index=index)
    return many, fill, beta, beta_lag, ps_hi, ps_edge, pp_out, stream_many


def verify(out_dir, emitted=None):
    if emitted is None:
        emitted = {
            "many": read_out(os.path.join(out_dir, "many_out.bin"), MANY_FEATURES),
            "fill": read_out(os.path.join(out_dir, "fill_out.bin"), FILL_FEATURES),
            "beta": read_out(os.path.join(out_dir, "beta_out.bin"), BETA_FEATURES),
            "beta_lag": read_out(os.path.join(out_dir, "beta_lag_out.bin"), BETA_LAG_FEATURES),
            "paired_hi": read_out(os.path.join(out_dir, "paired_hi_out.bin"), PAIRED_STREAM_FEATURES),
            "paired_edge": read_out(os.path.join(out_dir, "paired_edge_out.bin"), PAIRED_STREAM_FEATURES),
            "paired_panel": read_out(os.path.join(out_dir, "paired_panel_out.bin"), PAIRED_PANEL_FEATURES),
        }
    many, fill, beta, beta_lag, ps_hi, ps_edge, pp_out, stream_many = expected_outputs()
    problems = []
    p1, n_many = check_against("pandas many_stocks", emitted["many"], many, MANY_FEATURES)
    p2, n_fill = check_against("pandas pipeline_fill", emitted["fill"], fill, FILL_FEATURES)
    p_b, n_beta = check_against("pandas market_beta", emitted["beta"], beta, BETA_FEATURES)
    p_bl, n_blag = check_against("pandas market_beta_lagged", emitted["beta_lag"], beta_lag, BETA_LAG_FEATURES)
    p_hi, n_hi = check_against("pandas paired_hi", emitted["paired_hi"], ps_hi, PAIRED_STREAM_FEATURES)
    p_ed, n_ed = check_against("pandas paired_edge", emitted["paired_edge"], ps_edge, PAIRED_STREAM_FEATURES)
    p_pp, n_pp = check_against("pandas paired_panel", emitted["paired_panel"], pp_out, PAIRED_PANEL_FEATURES)
    problems = p1 + p2 + p_b + p_bl + p_hi + p_ed + p_pp
    # Exact 2-pair correlation check (+1.0 and -1.0) on edge_cases
    edge_corr = [v for _, v in emitted["paired_edge"]["corr10"][""]]
    if not (edge_corr[1] == 1.0 and edge_corr[3] == -1.0):
        problems.append(f"paired_edge corr10 2-pair values not exact +-1.0: {edge_corr[1]!r}, {edge_corr[3]!r}")
    # Where it differs from pandas, say whether the Python streaming backend
    # differs in the same place, which points at the panel layer or the step.
    stream_as_series = {
        name: {sym: pd.Series([v for _, v in r], index=pd.DatetimeIndex(np.array([t for t, _ in r], dtype="datetime64[ns]")))
               for sym, r in stream_many[name].items()}
        for name in MANY_FEATURES
    }
    p3, _ = check_against("python-stream", emitted["many"], stream_as_series, MANY_FEATURES)
    for p in problems[:20]:
        print("DIFF", p)
    for p in p3[:20]:
        print("DIFF", p)
    if problems:
        print(f"OCAML PANEL CHECK FAILED: {len(problems)} differences from pandas")
        return 1
    n_paired = n_beta + n_blag + n_hi + n_ed + n_pp
    print(f"OCaml Incremental matches pandas: many_stocks {n_many:,} feature rows over "
          f"{len(MANY_FEATURES)} features, pipeline_fill {n_fill:,} rows, "
          f"paired {n_paired:,} rows (market_beta {n_beta:,}, market_beta_lagged {n_blag:,}, "
          f"streams {n_hi + n_ed:,}, panel_pair {n_pp:,}), within {TOL:g} relative")
    if p3:
        print(f"note: {len(p3)} differences from the Python streaming backend")
    return 0


def selftest():
    """Feed the verifier the Python streaming backend's output, to check this
    script's own plumbing where OCaml is not installed."""
    mid, flow, index = invented_panel()
    st = hitherto.compile_file(MANY, backend="stream").stream().replay(mid=mid, flow=flow, index=index)
    smid, sflow = invented_stream()
    sf = hitherto.compile_file(FILL, backend="stream").stream().replay(mid=smid, flow=sflow)
    bmid, bindex = invented_beta_panel()
    sb = hitherto.compile_file(BETA, backend="stream").stream().replay(mid=bmid, index=bindex)
    sbl = hitherto.compile_file(BETA_LAG, backend="stream").stream().replay(mid=bmid, index=bindex)
    a_hi, b_hi, a_edge, b_edge, p1, p2, idx_s = invented_paired_streams()
    ps_s = hitherto.compile(PAIRED_STREAM_SRC, name="paired_stream.hto", backend="stream")
    shi = ps_s.stream().replay(a=a_hi, b=b_hi)
    sed = ps_s.stream().replay(a=a_edge, b=b_edge)
    spp = hitherto.compile(PAIRED_PANEL_SRC, name="paired_panel.hto", backend="stream").stream().replay(
        p1=p1, p2=p2, idx=idx_s
    )
    emitted = {
        "many": {name: {sym: list(r) for sym, r in st[name].items()} for name in MANY_FEATURES},
        "fill": {name: {"": list(sf[name])} for name in FILL_FEATURES},
        "beta": {name: {sym: list(r) for sym, r in sb[name].items()} for name in BETA_FEATURES},
        "beta_lag": {name: {sym: list(r) for sym, r in sbl[name].items()} for name in BETA_LAG_FEATURES},
        "paired_hi": {name: {"": list(shi[name])} for name in PAIRED_STREAM_FEATURES},
        "paired_edge": {name: {"": list(sed[name])} for name in PAIRED_STREAM_FEATURES},
        "paired_panel": {name: {sym: list(r) for sym, r in spp[name].items()} for name in PAIRED_PANEL_FEATURES},
    }
    return verify(None, emitted)


def run_all():
    """Prepare in a temporary directory, build with dune, replay and verify."""
    with tempfile.TemporaryDirectory(prefix="hto-ocaml-panels-") as tmp:
        prepare(tmp)
        build_cmds = [["dune", "build", "--profile", "release"]]
        if shutil.which("opam"):
            build_cmds.append(["opam", "exec", "--switch=default", "--", "dune", "build", "--profile", "release"])
        built = False
        for cmd in build_cmds:
            try:
                p = subprocess.run(cmd, cwd=tmp, capture_output=True, text=True)
            except FileNotFoundError:
                continue
            if p.returncode == 0:
                built = True
                break
        if not built:
            print("OCAML PANEL CHECK SKIPPED/FAILED: could not build with dune (needs core + incremental)")
            return 2
        subprocess.run([os.path.join(tmp, "_build", "default", "panel_main.exe"), tmp], cwd=tmp, check=True)
        return verify(tmp)


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--prepare", action="store_true")
    ap.add_argument("--verify", action="store_true")
    ap.add_argument("--run", action="store_true")
    ap.add_argument("--selftest", action="store_true")
    ap.add_argument("--out-dir", default=OUT_DIR)
    args = ap.parse_args()
    if args.selftest:
        return selftest()
    if args.run:
        return run_all()
    if args.prepare:
        prepare(args.out_dir)
    if args.verify:
        return verify(args.out_dir)
    if not (args.prepare or args.verify):
        ap.print_help()
    return 0


if __name__ == "__main__":
    sys.exit(main())
