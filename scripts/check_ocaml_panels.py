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
import sys

import numpy as np
import pandas as pd

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT)
sys.path.insert(0, os.path.join(ROOT, "runtime"))

import hitherto  # noqa: E402

OUT_DIR = "/tmp/hto-ocaml-panels"
MANY = os.path.join(ROOT, "examples", "many_stocks.hto")
FILL = os.path.join(ROOT, "examples", "pipeline_fill.hto")
MANY_FEATURES = ("momentum", "imbalance", "excess", "relative", "vs_market", "strength")
FILL_FEATURES = ("momentum", "imbalance")
TOL = 1e-9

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

let () =
  let argv = Sys.get_argv () in
  let dir = if Array.length argv > 1 then argv.(1) else "." in
  replay_many dir;
  replay_fill dir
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


def prepare(out_dir):
    os.makedirs(out_dir, exist_ok=True)
    mid, flow, index = invented_panel()
    rows = ordered_many(mid, flow, index)
    with open(os.path.join(out_dir, "many_events.bin"), "wb") as f:
        f.write(struct.pack("<Q", len(rows)))
        for t, _, code, sym, v in rows:
            sb = sym.encode("utf-8")
            f.write(struct.pack("<qBH", t, code, len(sb)) + sb + struct.pack("<d", v))
    smid, sflow = invented_stream()
    frows = ordered_fill(smid, sflow)
    with open(os.path.join(out_dir, "fill_events.bin"), "wb") as f:
        f.write(struct.pack("<Q", len(frows)))
        for t, _, code, v in frows:
            f.write(struct.pack("<qBd", t, code, v))
    for path, module in ((MANY, "many_stocks.ml"), (FILL, "pipeline_fill.ml")):
        with open(os.path.join(out_dir, module), "w", encoding="utf-8") as f:
            f.write(hitherto.compile_file(path, backend="ocaml").python)
    shutil.copy2(os.path.join(ROOT, "runtime", "hto_rt_incr.ml"), os.path.join(out_dir, "hto_rt_incr.ml"))
    for name, text in (("dune-project", DUNE_PROJECT), ("dune", DUNE), ("panel_main.ml", MAIN_ML.lstrip())):
        with open(os.path.join(out_dir, name), "w", encoding="utf-8") as f:
            f.write(text)
    print(f"Prepared {out_dir}: many_stocks {len(rows):,} rows over {len(mid)} symbols, pipeline_fill {len(frows):,} rows")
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
    stream_many = hitherto.compile_file(MANY, backend="stream").stream().replay(mid=mid, flow=flow, index=index)
    return many, fill, stream_many


def verify(out_dir, emitted_many=None, emitted_fill=None):
    if emitted_many is None:
        emitted_many = read_out(os.path.join(out_dir, "many_out.bin"), MANY_FEATURES)
        emitted_fill = read_out(os.path.join(out_dir, "fill_out.bin"), FILL_FEATURES)
    many, fill, stream_many = expected_outputs()
    problems, n_many = check_against("pandas", emitted_many, many, MANY_FEATURES)
    p2, n_fill = check_against("pandas", emitted_fill, fill, FILL_FEATURES)
    problems += p2
    # Where it differs from pandas, say whether the Python streaming backend
    # differs in the same place, which points at the panel layer or the step.
    stream_as_series = {
        name: {sym: pd.Series([v for _, v in r], index=pd.DatetimeIndex(np.array([t for t, _ in r], dtype="datetime64[ns]")))
               for sym, r in stream_many[name].items()}
        for name in MANY_FEATURES
    }
    p3, _ = check_against("python-stream", emitted_many, stream_as_series, MANY_FEATURES)
    for p in problems[:20]:
        print("DIFF", p)
    for p in p3[:20]:
        print("DIFF", p)
    if problems:
        print(f"OCAML PANEL CHECK FAILED: {len(problems)} differences from pandas")
        return 1
    print(f"OCaml Incremental matches pandas: many_stocks {n_many:,} feature rows over "
          f"{len(MANY_FEATURES)} features, pipeline_fill {n_fill:,} rows, within {TOL:g} relative")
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
    emitted_many = {name: {sym: list(r) for sym, r in st[name].items()} for name in MANY_FEATURES}
    emitted_fill = {name: {"": list(sf[name])} for name in FILL_FEATURES}
    return verify(None, emitted_many, emitted_fill)


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--prepare", action="store_true")
    ap.add_argument("--verify", action="store_true")
    ap.add_argument("--selftest", action="store_true")
    ap.add_argument("--out-dir", default=OUT_DIR)
    args = ap.parse_args()
    if args.selftest:
        return selftest()
    if args.prepare:
        prepare(args.out_dir)
    if args.verify:
        return verify(args.out_dir)
    if not (args.prepare or args.verify):
        ap.print_help()
    return 0


if __name__ == "__main__":
    sys.exit(main())
