#!/usr/bin/env python3
"""Live `top`, `across`, and watermark check for the OCaml `Incremental` backend.

Compiles `examples/many_stocks.hto`, `examples/market_beta.hto`, and a small
auxiliary program (`live_ops.hto`, covering `bar(..., at_start)`, `shift`,
`move_universe`, and `across` with `zscore`/`sum`/`count` where panel and
universe watermarks differ) to OCaml, builds a native dune executable, and
replays them in live mode (`~live:true`).

Requires:
  (a) after flush, the same output as pandas within 1e-9 relative, symbol by
      symbol, with identical timestamps and missing values;
  (b) every OCaml row is emitted at the exact same push index as the same row
      in the Python streaming backend's live replay (so no bar is released
      early or late);
  (c) no row stamped after the clock, and cross-sectional rows (`relative`,
      `strength`, `vs_market`) only once the watermark has reached them;
  (d) more than 90% of cross-sectional rows released before the end, printing
      the share and median/95th lateness as `scripts/check_stream_live.py` does;
  (e) live mode refuses out-of-order pushes, and explicit `advance ~wm`
      releases completed bars before `flush`;
  (f) with each row delayed by up to a lateness (scripts/check_late_rows.py)
      and `set_lateness` set, (a) and (b) still hold, a row later than the
      lateness is refused, and a row before one `advance` let in is refused.

Pass `--real-day` to also replay `examples/many_stocks.hto` live on the real
200-stock NASDAQ day in `demo/data/panels/2020-01-30/` and compare release push
indices and values with the Python streaming backend, in time order and with
each row delayed by up to 2 s.
"""

import argparse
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
sys.path.insert(0, os.path.join(ROOT, "scripts"))

import hitherto  # noqa: E402
from check_ocaml_panels import (  # noqa: E402
    BETA,
    BETA_FEATURES,
    MANY,
    MANY_FEATURES,
    TOL,
    check_against,
    invented_beta_panel,
    invented_panel,
    ns,
    ordered_beta,
    ordered_many,
    snapped_panel,
    write_panel_events,
)

CROSS = ("relative", "strength", "vs_market")
SEEDS = (7, 8, 9, 10)
# The panel of seed 11 has its times snapped to a 100 ms grid, so many rows
# share a timestamp. A row at the clock's own time says nothing new about what
# has arrived, so it must not move the watermark. The invented panels above
# never share a timestamp, and real ones do. Its rows are checked like the
# others but left out of the release figures, so those stay comparable with
# scripts/check_stream_live.py.
SNAPPED_SEED = 11
ALL_SEEDS = SEEDS + (SNAPPED_SEED,)
SEC = 1_000_000_000
REAL_DAY = "2020-01-30"
PANELS_DIR = os.path.join(ROOT, "demo", "data", "panels")
REAL_DATA_DIR = os.path.join(PANELS_DIR, REAL_DAY)


def use_day(day):
    """Point the real-day replay at demo/data/panels/DAY/."""
    global REAL_DAY, REAL_DATA_DIR
    REAL_DAY = day
    REAL_DATA_DIR = os.path.join(PANELS_DIR, day)


def real_days(asked):
    """The days --day names: dates, or `all` for every exported day."""
    if not asked:
        return ["2020-01-30"]
    if asked == ["all"]:
        return sorted(d for d in os.listdir(PANELS_DIR)
                      if os.path.exists(os.path.join(PANELS_DIR, d, "mid.parquet")))
    return asked
REAL_LATENESS = 2 * SEC

LIVE_OPS_SRC = """\
input mid   : Panel[event, lag 0ms]
input flow  : Panel[event, lag 0ms]
input index : Stream[event, lag 0ms]
let p_start     = shift(bar(mid, 1s, last, at_start), 1s)
let p_end       = bar(mid, 1s, last)
let u_now       = present(p_end)
let u_prev      = shift(u_now, 1s)
let mkt_mean    = across(p_end, u_now, mean)
let s_at_start  = shift(bar(mkt_mean, 2s, mean, at_start), 2s)
let s_at_end    = bar(mkt_mean, 2s, mean)
let p_idx_shift = shift(bar(flow, 1s, sum) + bar(index, 1s, last), 60s)
feature top_at_start   = across(p_start, top(p_start, 3), demean)
feature stream_at_start = shift(s_at_end, 2s) + s_at_start
feature z_prev_u       = across(p_end, u_prev, zscore)
feature sum_prev_p     = across(shift(p_end, 1s), u_now, sum)
feature cnt_now        = across(p_end, u_now, count)
feature moved_both     = across(shift(p_end, 1s), u_prev, demean)
feature asof_shifted   = asof(p_end, shift(index, 2s))
feature hold_none_wm   = across(p_end + p_idx_shift, u_now, demean)
# A plain stream's bars run to the reach of what they bar, worked out from
# the end of the sample, and not to the stream's own last row. Here `index`
# stops after ten seconds and the panels run on (docs/53).
feature idx_stale      = asof(mkt_mean, bar(index, 1s, count))
feature idx_moved      = bar(shift(index, 2s), 1s, count)
feature idx_early      = shift(bar(lead(index, 3s), 1s, count), 3s)
feature idx_twice      = bar(shift(bar(index, 1s, sum, at_start), 1s), 5s, count)
feature idx_both       = bar(index + shift(index, 1s), 2s, count)
# Two that make one input's watermark trail the other's, now that a stream's
# bars no longer hold theirs back at the stream's last row. In the first, a
# stock's first bar can arrive after the other side of the pair has moved
# on, and must start from that side's watermark. In the second, the bar
# stamped at its start trails by five seconds, and the sum must wait for it.
feature wm_new_symbol  = across(p_end + shift(asof(p_end, bar(index, 5s, last, at_start)), 5s), u_now, demean)
feature wm_trailing    = shift(asof(mkt_mean, bar(index, 5s, last, at_start)), 5s) + mkt_mean
# A stream filled or clocked symbol by symbol from a panel starts at the
# symbol's own first row (docs/57). META first comes after `index` has stopped,
# so it has no row in either.
feature fill_sp        = fill(index, flow)
feature asof_sp        = asof(index, mid)
"""
LIVE_OPS_FEATURES = (
    "top_at_start",
    "stream_at_start",
    "z_prev_u",
    "sum_prev_p",
    "cnt_now",
    "moved_both",
    "asof_shifted",
    "hold_none_wm",
    "idx_stale",
    "idx_moved",
    "idx_early",
    "idx_twice",
    "idx_both",
    "wm_new_symbol",
    "wm_trailing",
    "fill_sp",
    "asof_sp",
)
LIVE_OPS_STREAM_FEATURES = {"stream_at_start", "sum_prev_p", "cnt_now",
                            "idx_stale", "idx_moved", "idx_early", "idx_twice", "idx_both",
                            "wm_trailing"}

DUNE_PROJECT = "(lang dune 3.0)\n(name hto_ocaml_live)\n"
DUNE = "(executable\n (name live_main)\n (libraries core incremental))\n"

LIVE_MAIN_ML = r'''
open Core

(* Set from the command line for the late replays; 0 replays rows as they come. *)
let g_lateness = ref 0L

let write_timed_out path queues =
  let hdr = Bytes.create 8 in
  let slen_buf = Bytes.create 2 in
  let rec_buf = Bytes.create 24 in
  Out_channel.with_file path ~f:(fun oc ->
    List.iter queues ~f:(fun (_, _, q) ->
      Stdlib.Bytes.set_int64_le hdr 0 (Int64.of_int (Queue.length q));
      Out_channel.output_bytes oc hdr;
      Queue.iter q ~f:(fun (sym, (e : Hto_rt_incr.event), push_idx) ->
        Stdlib.Bytes.set_uint16_le slen_buf 0 (String.length sym);
        Out_channel.output_bytes oc slen_buf;
        Out_channel.output_string oc sym;
        Stdlib.Bytes.set_int64_le rec_buf 0 e.ts;
        Stdlib.Bytes.set_int64_le rec_buf 8 (Int64.bits_of_float e.value);
        Stdlib.Bytes.set_int64_le rec_buf 16 (Int64.of_int push_idx);
        Out_channel.output_bytes oc rec_buf)))
;;

let replay_many_live dir in_name out_name =
  let buf = In_channel.read_all (dir ^/ in_name) in
  let pos = ref 0 in
  let i64 () =
    let v = Stdlib.String.get_int64_le buf !pos in
    pos := !pos + 8;
    v
  in
  let n = Int64.to_int_exn (i64 ()) in
  let eng = Many_stocks.create ~live:true () in
  if Int64.(!g_lateness > 0L) then Many_stocks.set_lateness eng !g_lateness;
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
  let drain idx =
    List.iter queues ~f:(fun (_, get, q) ->
      List.iter (get eng) ~f:(fun (sym, e) -> Queue.enqueue q (sym, e, idx)))
  in
  let t0 = Time_ns.now () in
  for idx = 0 to n - 1 do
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
    drain idx
  done;
  Many_stocks.flush eng;
  drain (-1);
  let secs = Time_ns.Span.to_sec (Time_ns.diff (Time_ns.now ()) t0) in
  printf "%s: %d rows live in %.4fs (%.0f rows/s)\n%!" in_name n secs (Float.of_int n /. secs);
  write_timed_out (dir ^/ out_name) queues
;;

let replay_beta_live dir in_name out_name =
  let buf = In_channel.read_all (dir ^/ in_name) in
  let pos = ref 0 in
  let i64 () =
    let v = Stdlib.String.get_int64_le buf !pos in
    pos := !pos + 8;
    v
  in
  let n = Int64.to_int_exn (i64 ()) in
  let eng = Market_beta.create ~live:true () in
  if Int64.(!g_lateness > 0L) then Market_beta.set_lateness eng !g_lateness;
  let queues =
    [ "exposure", Market_beta.exposure, Queue.create ()
    ; "residual", Market_beta.residual, Queue.create ()
    ; "fit", Market_beta.fit, Queue.create ()
    ]
  in
  let drain idx =
    List.iter queues ~f:(fun (_, get, q) ->
      List.iter (get eng) ~f:(fun (sym, e) -> Queue.enqueue q (sym, e, idx)))
  in
  for idx = 0 to n - 1 do
    let ts = i64 () in
    let input = Char.to_int (String.get buf !pos) in
    pos := !pos + 1;
    let len = Stdlib.String.get_uint16_le buf !pos in
    pos := !pos + 2;
    let sym = String.sub buf ~pos:!pos ~len in
    pos := !pos + len;
    let value = Int64.float_of_bits (i64 ()) in
    (match input with
     | 0 -> Market_beta.push_mid eng ~sym ~ts value
     | _ -> Market_beta.push_index eng ~ts value);
    drain idx
  done;
  Market_beta.flush eng;
  drain (-1);
  write_timed_out (dir ^/ out_name) queues;
  printf "%s: %d rows live\n%!" in_name n
;;

let replay_live_ops dir in_name out_name =
  let buf = In_channel.read_all (dir ^/ in_name) in
  let pos = ref 0 in
  let i64 () =
    let v = Stdlib.String.get_int64_le buf !pos in
    pos := !pos + 8;
    v
  in
  let n = Int64.to_int_exn (i64 ()) in
  let eng = Live_ops.create ~live:true () in
  if Int64.(!g_lateness > 0L) then Live_ops.set_lateness eng !g_lateness;
  let queues =
    [ "top_at_start", Live_ops.top_at_start, Queue.create ()
    ; "stream_at_start", (fun e -> List.map (Live_ops.stream_at_start e) ~f:(fun r -> "", r)), Queue.create ()
    ; "z_prev_u", Live_ops.z_prev_u, Queue.create ()
    ; "sum_prev_p", (fun e -> List.map (Live_ops.sum_prev_p e) ~f:(fun r -> "", r)), Queue.create ()
    ; "cnt_now", (fun e -> List.map (Live_ops.cnt_now e) ~f:(fun r -> "", r)), Queue.create ()
    ; "moved_both", Live_ops.moved_both, Queue.create ()
    ; "asof_shifted", Live_ops.asof_shifted, Queue.create ()
    ; "hold_none_wm", Live_ops.hold_none_wm, Queue.create ()
    ; "idx_stale", (fun e -> List.map (Live_ops.idx_stale e) ~f:(fun r -> "", r)), Queue.create ()
    ; "idx_moved", (fun e -> List.map (Live_ops.idx_moved e) ~f:(fun r -> "", r)), Queue.create ()
    ; "idx_early", (fun e -> List.map (Live_ops.idx_early e) ~f:(fun r -> "", r)), Queue.create ()
    ; "idx_twice", (fun e -> List.map (Live_ops.idx_twice e) ~f:(fun r -> "", r)), Queue.create ()
    ; "idx_both", (fun e -> List.map (Live_ops.idx_both e) ~f:(fun r -> "", r)), Queue.create ()
    ; "wm_new_symbol", Live_ops.wm_new_symbol, Queue.create ()
    ; "wm_trailing", (fun e -> List.map (Live_ops.wm_trailing e) ~f:(fun r -> "", r)), Queue.create ()
    ; "fill_sp", Live_ops.fill_sp, Queue.create ()
    ; "asof_sp", Live_ops.asof_sp, Queue.create ()
    ]
  in
  let drain idx =
    List.iter queues ~f:(fun (_, get, q) ->
      List.iter (get eng) ~f:(fun (sym, e) -> Queue.enqueue q (sym, e, idx)))
  in
  for idx = 0 to n - 1 do
    let ts = i64 () in
    let input = Char.to_int (String.get buf !pos) in
    pos := !pos + 1;
    let len = Stdlib.String.get_uint16_le buf !pos in
    pos := !pos + 2;
    let sym = String.sub buf ~pos:!pos ~len in
    pos := !pos + len;
    let value = Int64.float_of_bits (i64 ()) in
    (match input with
     | 0 -> Live_ops.push_mid eng ~sym ~ts value
     | 1 -> Live_ops.push_flow eng ~sym ~ts value
     | _ -> Live_ops.push_index eng ~ts value);
    drain idx
  done;
  Live_ops.flush eng;
  drain (-1);
  write_timed_out (dir ^/ out_name) queues;
  printf "%s: %d rows live\n%!" in_name n
;;

let test_live_api () =
  (* 1. Out-of-order push must be refused in live mode. *)
  let eng = Many_stocks.create ~live:true () in
  Many_stocks.push_mid eng ~sym:"AAPL" ~ts:2_000_000_000L 100.0;
  let refused =
    try
      Many_stocks.push_mid eng ~sym:"MSFT" ~ts:1_500_000_000L 200.0;
      false
    with
    | Invalid_argument _ -> true
  in
  if not refused then failwith "live mode did not refuse out-of-order push";
  (* 2. Explicit advance at an exact bar boundary releases both `present`
     (`relative`) and `top` (`strength`) before flush. *)
  let eng2 = Many_stocks.create () in
  Many_stocks.push_mid eng2 ~sym:"AAPL" ~ts:500_000_000L 100.0;
  Many_stocks.push_mid eng2 ~sym:"MSFT" ~ts:600_000_000L 200.0;
  Many_stocks.push_flow eng2 ~sym:"AAPL" ~ts:500_000_000L 10.0;
  Many_stocks.push_flow eng2 ~sym:"MSFT" ~ts:600_000_000L 20.0;
  if not (List.is_empty (Many_stocks.relative eng2))
  then failwith "relative emitted before watermark";
  if not (List.is_empty (Many_stocks.strength eng2))
  then failwith "strength emitted before watermark";
  Many_stocks.advance eng2 ~wm:1_000_000_000L;
  let rel1 = Many_stocks.relative eng2 in
  if List.length rel1 <> 2
  then failwith (Printf.sprintf "expected 2 relative rows at 1s after advance, got %d" (List.length rel1));
  let str1 = Many_stocks.strength eng2 in
  if List.length str1 <> 2
  then failwith (Printf.sprintf "expected 2 strength rows at 1s after exact-boundary advance (top wm >= t), got %d" (List.length str1));
  let aapl_s = List.Assoc.find_exn str1 ~equal:String.equal "AAPL" in
  let msft_s = List.Assoc.find_exn str1 ~equal:String.equal "MSFT" in
  if Float.is_nan aapl_s.value || Float.is_nan msft_s.value || not Float.(aapl_s.value < msft_s.value)
  then failwith (Printf.sprintf "expected ranked strength values at 1s after exact-boundary advance (top wm >= t), got AAPL=%f MSFT=%f" aapl_s.value msft_s.value);
  Many_stocks.push_mid eng2 ~sym:"AAPL" ~ts:1_500_000_000L 102.0;
  Many_stocks.push_mid eng2 ~sym:"MSFT" ~ts:1_600_000_000L 202.0;
  Many_stocks.advance eng2 ~wm:2_000_000_000L;
  let rel2 = Many_stocks.relative eng2 in
  if List.length rel2 <> 2
  then failwith (Printf.sprintf "expected 2 relative rows at 2s after advance, got %d" (List.length rel2));
  (* Verify AAPL return (+2%) > MSFT return (+1%), so demeaned AAPL > 0 and MSFT < 0. *)
  let aapl = List.Assoc.find_exn rel2 ~equal:String.equal "AAPL" in
  let msft = List.Assoc.find_exn rel2 ~equal:String.equal "MSFT" in
  if not Float.(aapl.value > 0.0 && msft.value < 0.0)
  then failwith "unexpected relative values after explicit advance";
  (* 3. Lateness: a row up to the lateness late is held, one later is refused,
     and the lateness is fixed once a row is pushed. *)
  let eng3 = Many_stocks.create ~live:true () in
  (match Many_stocks.set_lateness eng3 (-1L) with
   | () -> failwith "a negative lateness was taken"
   | exception Invalid_argument _ -> ());
  Many_stocks.set_lateness eng3 1_000_000_000L;
  if not Int64.(Many_stocks.lateness eng3 = 1_000_000_000L) then failwith "lateness not kept";
  Many_stocks.push_mid eng3 ~sym:"AAPL" ~ts:2_000_000_000L 100.0;
  Many_stocks.push_mid eng3 ~sym:"MSFT" ~ts:1_000_000_000L 200.0;
  (match Many_stocks.push_mid eng3 ~sym:"MSFT" ~ts:999_999_999L 200.0 with
   | () -> failwith "a row later than the lateness was taken"
   | exception Invalid_argument _ -> ());
  (match Many_stocks.set_lateness eng3 0L with
   | () -> failwith "the lateness changed after a push"
   | exception Failure _ -> ());
  (* 4. advance lets held rows up to its watermark in; then a row before one
     that went in is refused, though it is within the lateness. *)
  let eng4 = Many_stocks.create ~live:true () in
  Many_stocks.set_lateness eng4 1_000_000_000L;
  Many_stocks.push_mid eng4 ~sym:"AAPL" ~ts:5_000_000_000L 100.0;
  Many_stocks.push_mid eng4 ~sym:"MSFT" ~ts:4_500_000_000L 200.0;
  Many_stocks.advance eng4 ~wm:4_800_000_000L;
  (match Many_stocks.push_mid eng4 ~sym:"AAPL" ~ts:4_200_000_000L 100.0 with
   | () -> failwith "a row before one that advance let in was taken"
   | exception Invalid_argument _ -> ());
  printf "live API checks passed (out-of-order refusal + explicit advance + lateness)\n%!"
;;

let () =
  let argv = Sys.get_argv () in
  let dir = if Array.length argv > 1 then argv.(1) else "." in
  let mode = if Array.length argv > 2 then argv.(2) else "invented" in
  if String.equal mode "real"
  then (
    Array.iteri argv ~f:(fun i a ->
      if i >= 3 && String.is_prefix a ~prefix:"late="
      then g_lateness := Int64.of_string (String.drop_prefix a 5));
    replay_many_live dir "real_events.bin" "real_out.bin")
  else (
    test_live_api ();
    List.iter [ 7; 8; 9; 10; 11 ] ~f:(fun seed ->
      replay_many_live
        dir
        (Printf.sprintf "many_s%d_events.bin" seed)
        (Printf.sprintf "many_s%d_out.bin" seed));
    replay_beta_live dir "beta_events.bin" "beta_out.bin";
    replay_live_ops dir "live_ops_events.bin" "live_ops_out.bin";
    (* The same programs again, each row delayed by up to the lateness. *)
    Array.iteri argv ~f:(fun i a ->
      if i >= 3
      then (
        g_lateness := Int64.of_string a;
        let p = "late" ^ a ^ "_" in
        List.iter [ 7; 8; 9; 10; 11 ] ~f:(fun seed ->
          replay_many_live
            dir
            (Printf.sprintf "%smany_s%d_events.bin" p seed)
            (Printf.sprintf "%smany_s%d_out.bin" p seed));
        replay_beta_live dir (p ^ "beta_events.bin") (p ^ "beta_out.bin");
        replay_live_ops dir (p ^ "live_ops_events.bin") (p ^ "live_ops_out.bin")));
    g_lateness := 0L)
;;
'''


def read_timed_out(path, names):
    """Returns {feature: {sym: [(ts, val, push_idx), ...]}}."""
    out = {}
    with open(path, "rb") as f:
        for name in names:
            (n,) = struct.unpack("<Q", f.read(8))
            by_sym = {}
            for _ in range(n):
                (slen,) = struct.unpack("<H", f.read(2))
                sym = f.read(slen).decode("utf-8")
                t, bits, pidx = struct.unpack("<qqq", f.read(24))
                val = struct.unpack("<d", struct.pack("<q", bits))[0]
                by_sym.setdefault(sym, []).append((t, val, pidx))
            out[name] = by_sym
    return out


def strip_idx(timed):
    return {
        name: {sym: [(t, v) for t, v, _ in rows] for sym, rows in by_sym.items()}
        for name, by_sym in timed.items()
    }


def python_live_many(mid, flow, index, rows, lateness=0):
    eng = hitherto.compile_file(MANY, backend="stream").stream()
    eng.live = True
    eng.set_lateness(lateness)
    out = {name: {} for name in MANY_FEATURES}
    for idx, (t, _, code, sym, v) in enumerate(rows):
        if code == 0:
            eng.push_panel("mid", sym, t, v)
        elif code == 1:
            eng.push_panel("flow", sym, t, v)
        else:
            eng.push("index", t, v)
        for name, drained in eng.drain().items():
            for s, rr in drained.items():
                if rr:
                    out[name].setdefault(s, []).extend((rt, rv, idx) for rt, rv in rr)
    eng.flush()
    for name, drained in eng.drain().items():
        for s, rr in drained.items():
            if rr:
                out[name].setdefault(s, []).extend((rt, rv, -1) for rt, rv in rr)
    return out


def python_live_beta(rows, lateness=0):
    eng = hitherto.compile_file(BETA, backend="stream").stream()
    eng.live = True
    eng.set_lateness(lateness)
    out = {name: {} for name in BETA_FEATURES}
    for idx, (t, _, code, sym, v) in enumerate(rows):
        if code == 0:
            eng.push_panel("mid", sym, t, v)
        else:
            eng.push("index", t, v)
        for name, drained in eng.drain().items():
            for s, rr in drained.items():
                if rr:
                    out[name].setdefault(s, []).extend((rt, rv, idx) for rt, rv in rr)
    eng.flush()
    for name, drained in eng.drain().items():
        for s, rr in drained.items():
            if rr:
                out[name].setdefault(s, []).extend((rt, rv, -1) for rt, rv in rr)
    return out


def python_live_ops(rows, lateness=0):
    eng = hitherto.compile(LIVE_OPS_SRC, name="live_ops.hto", backend="stream").stream()
    eng.live = True
    eng.set_lateness(lateness)
    out = {name: {} for name in LIVE_OPS_FEATURES}
    for idx, (t, _, code, sym, v) in enumerate(rows):
        if code == 0:
            eng.push_panel("mid", sym, t, v)
        elif code == 1:
            eng.push_panel("flow", sym, t, v)
        else:
            eng.push("index", t, v)
        for name, drained in eng.drain().items():
            if name in LIVE_OPS_STREAM_FEATURES:
                if drained:
                    out[name].setdefault("", []).extend((rt, rv, idx) for rt, rv in drained)
            else:
                for s, rr in drained.items():
                    if rr:
                        out[name].setdefault(s, []).extend((rt, rv, idx) for rt, rv in rr)
    eng.flush()
    for name, drained in eng.drain().items():
        if name in LIVE_OPS_STREAM_FEATURES:
            if drained:
                out[name].setdefault("", []).extend((rt, rv, -1) for rt, rv in drained)
        else:
            for s, rr in drained.items():
                if rr:
                    out[name].setdefault(s, []).extend((rt, rv, -1) for rt, rv in rr)
    return out


def compare_release_pushes(label, ocaml_timed, py_timed, features):
    """Require identical timestamps, values within TOL, identical missingness,
    and IDENTICAL push index for every single emitted row."""
    problems = []
    n_rows = 0
    for name in features:
        syms = sorted(set(ocaml_timed[name]) | set(py_timed[name]))
        for sym in syms:
            oc = ocaml_timed[name].get(sym, [])
            py = py_timed[name].get(sym, [])
            n_rows += len(oc)
            if len(oc) != len(py):
                problems.append(f"{label} {name}[{sym}]: row count {len(oc)} vs python {len(py)}")
                continue
            oc_ts = np.array([t for t, _, _ in oc], dtype="int64")
            py_ts = np.array([t for t, _, _ in py], dtype="int64")
            if not np.array_equal(oc_ts, py_ts):
                problems.append(f"{label} {name}[{sym}]: timestamps differ from python stream")
                continue
            oc_idx = np.array([i for _, _, i in oc], dtype="int64")
            py_idx = np.array([i for _, _, i in py], dtype="int64")
            if not np.array_equal(oc_idx, py_idx):
                diff_pos = int(np.nonzero(oc_idx != py_idx)[0][0])
                problems.append(
                    f"{label} {name}[{sym}]: release push differs at row {diff_pos} "
                    f"(t={oc_ts[diff_pos]}): ocaml push {oc_idx[diff_pos]} vs python push {py_idx[diff_pos]} "
                    f"({int(np.sum(oc_idx != py_idx))} rows differ)"
                )
                continue
            oc_v = np.array([v for _, v, _ in oc], dtype="float64")
            py_v = np.array([v for _, v, _ in py], dtype="float64")
            on, pn = np.isnan(oc_v), np.isnan(py_v)
            if not np.array_equal(on, pn):
                problems.append(f"{label} {name}[{sym}]: missing-value differences vs python stream")
                continue
            both = ~on
            if np.any(both):
                a, b = py_v[both], oc_v[both]
                if not np.array_equal(np.isinf(a), np.isinf(b)):
                    problems.append(f"{label} {name}[{sym}]: infinite-value differences vs python stream")
                    continue
                fin = ~np.isinf(a)
                if np.any(fin):
                    rel = float(np.max(np.abs(a[fin] - b[fin]) / np.maximum(np.abs(a[fin]), 1e-12)))
                    if rel > TOL:
                        problems.append(f"{label} {name}[{sym}]: max rel diff vs python {rel:.3e}")
    return problems, n_rows


def build_dune_project(tmp):
    for path, module in (
        (MANY, "many_stocks.ml"),
        (BETA, "market_beta.ml"),
    ):
        with open(os.path.join(tmp, module), "w", encoding="utf-8") as f:
            f.write(hitherto.compile_file(path, backend="ocaml").python)
    with open(os.path.join(tmp, "live_ops.ml"), "w", encoding="utf-8") as f:
        f.write(hitherto.compile(LIVE_OPS_SRC, name="live_ops.hto", backend="ocaml").python)
    shutil.copy(os.path.join(ROOT, "runtime", "hto_rt_incr.ml"), os.path.join(tmp, "hto_rt_incr.ml"))
    for name, text in (("dune-project", DUNE_PROJECT), ("dune", DUNE), ("live_main.ml", LIVE_MAIN_ML.lstrip())):
        with open(os.path.join(tmp, name), "w", encoding="utf-8") as f:
            f.write(text)

    build_cmds = [["dune", "build", "--profile", "release"]]
    if shutil.which("opam"):
        build_cmds.append(["opam", "exec", "--switch=default", "--", "dune", "build", "--profile", "release"])
    last_err = ""
    for cmd in build_cmds:
        try:
            p = subprocess.run(cmd, cwd=tmp, capture_output=True, text=True)
        except FileNotFoundError:
            continue
        if p.returncode == 0:
            return os.path.join(tmp, "_build", "default", "live_main.exe")
        last_err = p.stdout + p.stderr
    print("OCAML LIVE CHECK FAILED: could not build with dune (needs core + incremental)")
    if last_err:
        print(last_err)
    return None


def live_panel(seed):
    return snapped_panel(seed) if seed == SNAPPED_SEED else invented_panel(seed)


def compute_clock_and_wm(rows):
    """For each push index i, returns (clock_at[i], wm_at[i])."""
    clocks = []
    wms = []
    clock = None
    wm = None
    for t, _, _, _, _ in rows:
        if clock is not None and t > clock:
            wm = clock
        clock = t
        clocks.append(clock)
        wms.append(wm)
    return clocks, wms


def _py_many(rows, lateness):
    return python_live_many(None, None, None, rows, lateness)


ccl_py = {"many": _py_many, "beta": python_live_beta}


def run_invented():
    with tempfile.TemporaryDirectory(prefix="hto-ocaml-live-") as tmp:
        seed_data = {}
        for seed in ALL_SEEDS:
            mid, flow, index = live_panel(seed)
            rows = ordered_many(mid, flow, index)
            write_panel_events(os.path.join(tmp, f"many_s{seed}_events.bin"), rows)
            seed_data[seed] = (mid, flow, index, rows)

        bmid, bindex = invented_beta_panel()
        brows = ordered_beta(bmid, bindex)
        write_panel_events(os.path.join(tmp, "beta_events.bin"), brows)

        lmid, lflow, lindex_full = invented_panel(7)
        # Keep only the first 10s of `index` (well before META starts at 40s) so
        # `shift(index, 2s)` and `panel_pair` with a stopped stream-bar are tested.
        cut = lindex_full.index[0] + pd.Timedelta("10s")
        lindex = lindex_full[lindex_full.index < cut]
        lrows = ordered_many(lmid, lflow, lindex)
        write_panel_events(os.path.join(tmp, "live_ops_events.bin"), lrows)

        # The programs again with each row delayed by up to a lateness
        # (scripts/check_late_rows.py); live_ops is this file's own.
        import check_late_rows as clr
        lo_exp_raw = hitherto.compile(LIVE_OPS_SRC, name="live_ops.hto", backend="pandas").run(
            mid=lmid, flow=lflow, index=lindex)["features"]
        late_progs = [p for p in clr.programs() if p[1].startswith("many_s") or p[1] == "beta"]
        late_progs = [
            (label, tag, lseed, lrows_, (lambda r, l, _m=ccl_py[tag[:4]]: _m(r, l)), lexp, lfeat)
            for label, tag, lseed, lrows_, _, lexp, lfeat in late_progs
        ] + [("live_ops", "live_ops", 22, lrows, python_live_ops,
              {f: ({"": lo_exp_raw[f]} if f in LIVE_OPS_STREAM_FEATURES else lo_exp_raw[f])
               for f in LIVE_OPS_FEATURES}, LIVE_OPS_FEATURES)]
        for _, tag, lseed, lrows_, _, _, _ in late_progs:
            for lateness in clr.LATENESSES:
                write_panel_events(os.path.join(tmp, f"late{lateness}_{tag}_events.bin"),
                                   clr.late_order(lrows_, lateness, lseed))

        exe = build_dune_project(tmp)
        if exe is None:
            return 2

        subprocess.run([exe, tmp, "invented"] + [str(x) for x in clr.LATENESSES], cwd=tmp, check=True)

        totals = {name: [0, 0] for name in CROSS}
        lags = {name: [] for name in CROSS}
        for seed in ALL_SEEDS:
            mid, flow, index, rows = seed_data[seed]
            oc_timed = read_timed_out(os.path.join(tmp, f"many_s{seed}_out.bin"), MANY_FEATURES)
            oc_plain = strip_idx(oc_timed)
            expected = hitherto.compile_file(MANY, backend="pandas").run(
                mid=mid, flow=flow, index=index
            )["features"]
            problems, n_rows = check_against(f"pandas seed {seed}", oc_plain, expected, MANY_FEATURES)
            assert not problems, f"seed {seed} pandas diff: {problems[:5]}"

            py_timed = python_live_many(mid, flow, index, rows)
            p_push, _ = compare_release_pushes(f"many seed {seed}", oc_timed, py_timed, MANY_FEATURES)
            assert not p_push, f"seed {seed} push-parity diff: {p_push[:5]}"

            clocks, wms = compute_clock_and_wm(rows)
            for name in MANY_FEATURES:
                for sym, rlist in oc_timed[name].items():
                    for t, _, pidx in rlist:
                        if pidx < 0:
                            continue
                        clock = clocks[pidx]
                        wm = wms[pidx]
                        assert t <= clock, (
                            f"seed {seed}: {name}[{sym}] row at {t} emitted at clock {clock}"
                        )
                        if name in CROSS:
                            assert wm is not None and t <= wm, (
                                f"seed {seed}: {name}[{sym}] row at {t} released before watermark ({wm!r})"
                            )
                            if seed in SEEDS:
                                lags[name].append((clock - t) / SEC)
                    if name in CROSS and seed in SEEDS:
                        totals[name][0] += sum(1 for _, _, i in rlist if i >= 0)
                        totals[name][1] += len(rlist)
            print(
                "  seed %d: %s feature rows match pandas & python-stream push-for-push; no row released early"
                % (seed, format(n_rows, ","))
            )

        for name in CROSS:
            live, total = totals[name]
            frac = live / total
            med = float(np.median(lags[name])) if lags[name] else float("nan")
            p95 = float(np.percentile(lags[name], 95)) if lags[name] else float("nan")
            print(
                "  %-9s %5.1f%% of %s rows released before the end; lag median %.2fs, 95th %.2fs"
                % (name, 100 * frac, format(total, ","), med, p95)
            )
            assert frac > 0.9, f"{name}: only {100 * frac:.1f}% released live"

        # Check market_beta.hto live push-for-push against Python streaming & pandas
        beta_oc = read_timed_out(os.path.join(tmp, "beta_out.bin"), BETA_FEATURES)
        beta_exp = hitherto.compile_file(BETA, backend="pandas").run(mid=bmid, index=bindex)["features"]
        p_bp, n_beta = check_against("pandas market_beta", strip_idx(beta_oc), beta_exp, BETA_FEATURES)
        assert not p_bp, f"market_beta pandas diff: {p_bp[:5]}"
        beta_py = python_live_beta(brows)
        p_bs, _ = compare_release_pushes("market_beta", beta_oc, beta_py, BETA_FEATURES)
        assert not p_bs, f"market_beta push-parity diff: {p_bs[:5]}"
        b_live = sum(
            1 for f in BETA_FEATURES for rr in beta_oc[f].values() for _, _, i in rr if i >= 0
        )
        print(
            "  market_beta: %s feature rows match pandas & python-stream push-for-push (%5.1f%% released before flush)"
            % (format(n_beta, ","), 100 * b_live / n_beta)
        )

        # Check live_ops.hto (at_start, shift, move_universe, across zscore/sum/count)
        lo_oc = read_timed_out(os.path.join(tmp, "live_ops_out.bin"), LIVE_OPS_FEATURES)
        lo_exp_raw = hitherto.compile(LIVE_OPS_SRC, name="live_ops.hto", backend="pandas").run(
            mid=lmid, flow=lflow, index=lindex
        )["features"]
        lo_exp = {
            f: ({"": lo_exp_raw[f]} if f in LIVE_OPS_STREAM_FEATURES else lo_exp_raw[f])
            for f in LIVE_OPS_FEATURES
        }
        p_lp, n_lo = check_against("pandas live_ops", strip_idx(lo_oc), lo_exp, LIVE_OPS_FEATURES)
        assert not p_lp, f"live_ops pandas diff: {p_lp[:5]}"
        lo_py = python_live_ops(lrows)
        p_ls, _ = compare_release_pushes("live_ops", lo_oc, lo_py, LIVE_OPS_FEATURES)
        assert not p_ls, f"live_ops push-parity diff: {p_ls[:5]}"
        print(
            "  live_ops (at_start, shift, move_universe, across zscore/sum/count): "
            "%s rows match pandas & python-stream push-for-push"
            % format(n_lo, ",")
        )

        n_late = 0
        for label, tag, lseed, lrows_, replay, lexpected, lfeatures in late_progs:
            for lateness in clr.LATENESSES:
                got = read_timed_out(os.path.join(tmp, f"late{lateness}_{tag}_out.bin"), lfeatures)
                lab = f"{label} lateness {lateness}"
                p_lp, n_l = check_against("pandas " + lab, strip_idx(got), lexpected, lfeatures)
                assert not p_lp, f"{lab} pandas diff: {p_lp[:5]}"
                p_ls, _ = compare_release_pushes(lab, got, replay(clr.late_order(lrows_, lateness, lseed), lateness),
                                                 lfeatures)
                assert not p_ls, f"{lab} push-parity diff: {p_ls[:5]}"
                n_late += n_l
        print(
            "  late rows (each row delayed up to %s ms): %s rows over %d programs match pandas & "
            "python-stream push-for-push"
            % (" and ".join(str(x // 1_000_000) for x in clr.LATENESSES), format(n_late, ","), len(late_progs))
        )

    print(
        "OCaml Incremental live verified: pandas parity + exact push-index parity with Python stream "
        "on %d many_stocks seeds (one with shared timestamps), market_beta, and live_ops, in time order "
        "and with late rows" % len(ALL_SEEDS)
    )
    return 0


def load_real_day():
    mid_df = pd.read_parquet(os.path.join(REAL_DATA_DIR, "mid.parquet"))
    flow_df = pd.read_parquet(os.path.join(REAL_DATA_DIR, "flow.parquet"))
    idx_df = pd.read_parquet(os.path.join(REAL_DATA_DIR, "index.parquet"))

    def to_panel(df):
        out = {}
        for sym, g in df.groupby("symbol", sort=True):
            out[sym] = pd.Series(
                g["value"].to_numpy(dtype="float64"),
                index=pd.DatetimeIndex(g["ts"]),
            )
        return out

    mid = to_panel(mid_df)
    flow = to_panel(flow_df)
    index = pd.Series(
        idx_df["value"].to_numpy(dtype="float64"),
        index=pd.DatetimeIndex(idx_df["ts"]),
    )
    return mid, flow, index


def run_real_day(py_limit=20000):
    if not os.path.exists(os.path.join(REAL_DATA_DIR, "mid.parquet")):
        print(f"real-day skipped: demo/data/panels/{REAL_DAY}/ not present")
        return 2

    mid, flow, index = load_real_day()
    rows = ordered_many(mid, flow, index)
    print(f"real day {REAL_DAY}: {len(mid)} symbols, {len(rows):,} input rows")

    with tempfile.TemporaryDirectory(prefix="hto-ocaml-live-real-") as tmp:
        write_panel_events(os.path.join(tmp, "real_events.bin"), rows)
        exe = build_dune_project(tmp)
        if exe is None:
            return 2

        subprocess.run([exe, tmp, "real"], cwd=tmp, check=True)
        oc_timed = read_timed_out(os.path.join(tmp, "real_out.bin"), MANY_FEATURES)

        # Full-day parity against pandas + causality + live release stats
        t0 = time.perf_counter()
        expected = hitherto.compile_file(MANY, backend="pandas").run(
            mid=mid, flow=flow, index=index
        )["features"]
        pd_secs = time.perf_counter() - t0
        problems, n_rows = check_against("real-day pandas", strip_idx(oc_timed), expected, MANY_FEATURES)
        if problems:
            for p in problems[:10]:
                print("DIFF", p)
            print(f"REAL-DAY PANDAS CHECK FAILED: {len(problems)} differences")
            return 1
        print(f"  full day: {n_rows:,} OCaml live feature rows match pandas within {TOL:g} relative (pandas {pd_secs:.2f}s)")

        clocks, wms = compute_clock_and_wm(rows)
        for name in CROSS:
            live = total = 0
            lags = []
            for sym, rlist in oc_timed[name].items():
                total += len(rlist)
                for t, _, pidx in rlist:
                    if pidx >= 0:
                        live += 1
                        assert t <= clocks[pidx]
                        assert wms[pidx] is not None and t <= wms[pidx]
                        lags.append((clocks[pidx] - t) / SEC)
            frac = live / total
            med = float(np.median(lags)) if lags else float("nan")
            p95 = float(np.percentile(lags, 95)) if lags else float("nan")
            print(
                "  real %-9s %5.1f%% of %s rows released before the end; lag median %.2fs, 95th %.2fs"
                % (name, 100 * frac, format(total, ","), med, p95)
            )
            assert frac > 0.99, f"real {name}: only {100 * frac:.1f}% released live"

        # Push-for-push comparison against Python streaming on the first `py_limit` rows (0 = full day)
        slice_rows = rows if py_limit <= 0 or py_limit >= len(rows) else rows[:py_limit]
        if len(slice_rows) == len(rows):
            oc_slice = oc_timed
        else:
            write_panel_events(os.path.join(tmp, "real_events.bin"), slice_rows)
            subprocess.run([exe, tmp, "real"], cwd=tmp, check=True)
            oc_slice = read_timed_out(os.path.join(tmp, "real_out.bin"), MANY_FEATURES)

        t0 = time.perf_counter()
        py_slice = python_live_many(mid, flow, index, slice_rows)
        py_secs = time.perf_counter() - t0
        p_push, n_slice = compare_release_pushes("real-day slice", oc_slice, py_slice, MANY_FEATURES)
        if p_push:
            for p in p_push[:10]:
                print("DIFF", p)
            print(f"REAL-DAY PYTHON PUSH-PARITY FAILED: {len(p_push)} differences")
            return 1
        print(
            f"  python stream push-parity on {len(slice_rows):,} real input rows: "
            f"{n_slice:,} feature rows match push-for-push within {TOL:g} relative (python {py_secs:.2f}s)"
        )

        # The whole day again with each row delayed by up to REAL_LATENESS,
        # then the slice against the Python engine with the same delays.
        import check_late_rows as clr
        late_rows = clr.late_order_np(rows, REAL_LATENESS, 30)
        n_inv = clr.inversions(late_rows)
        write_panel_events(os.path.join(tmp, "real_events.bin"), late_rows)
        del late_rows
        subprocess.run([exe, tmp, "real", f"late={REAL_LATENESS}"], cwd=tmp, check=True)
        late_timed = read_timed_out(os.path.join(tmp, "real_out.bin"), MANY_FEATURES)
        problems, n_late = check_against("real-day late pandas", strip_idx(late_timed), expected, MANY_FEATURES)
        if problems:
            for p in problems[:10]:
                print("DIFF", p)
            print(f"REAL-DAY LATE PANDAS CHECK FAILED: {len(problems)} differences")
            return 1
        del late_timed
        print(f"  full day, rows delayed up to {REAL_LATENESS // 1_000_000} ms ({n_inv:,} arrive out of order): "
              f"{n_late:,} feature rows match pandas")
        late_slice = clr.late_order(slice_rows, REAL_LATENESS, 31)
        write_panel_events(os.path.join(tmp, "real_events.bin"), late_slice)
        subprocess.run([exe, tmp, "real", f"late={REAL_LATENESS}"], cwd=tmp, check=True)
        oc_late = read_timed_out(os.path.join(tmp, "real_out.bin"), MANY_FEATURES)
        p_push, n_ls = compare_release_pushes("real-day late slice", oc_late,
                                              python_live_many(None, None, None, late_slice, REAL_LATENESS),
                                              MANY_FEATURES)
        if p_push:
            for p in p_push[:10]:
                print("DIFF", p)
            print(f"REAL-DAY LATE PUSH-PARITY FAILED: {len(p_push)} differences")
            return 1
        print(f"  the same delays on {len(slice_rows):,} real input rows: {n_ls:,} feature rows match "
              f"Python stream push-for-push")

    print(
        f"OCaml Incremental real-day live verified on {REAL_DAY}: {n_rows:,} feature rows across {len(mid)} stocks "
        f"match pandas, and {n_slice:,} rows on {len(slice_rows):,} real inputs match Python stream push-for-push"
    )
    return 0


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--real-day", action="store_true", help="also replay a 200-stock day (2020-01-30 unless --day)")
    ap.add_argument("--day", action="append", default=[],
                    help="exported day to replay (YYYY-MM-DD, may be repeated, or `all`); default 2020-01-30")
    ap.add_argument("--only-real-day", action="store_true", help="only replay the 200-stock day(s)")
    ap.add_argument(
        "--real-py-limit",
        type=int,
        default=20000,
        help="number of real-day input rows to compare push-for-push against Python stream (0 = full day)",
    )
    args = ap.parse_args()
    if not args.only_real_day:
        rc = run_invented()
        if rc != 0:
            return rc
    if args.real_day or args.only_real_day:
        for day in real_days(args.day):
            use_day(day)
            rc = run_real_day(py_limit=args.real_py_limit)
            if rc != 0:
                return rc
    return 0


if __name__ == "__main__":
    sys.exit(main())
