"""Live `top`, `across`, and watermark check for the Rust backend (`--backend rust`).

Compiles the same four programs as scripts/check_cpp_live.py (many_stocks,
market_beta, live_ops and extra_ops) to Rust, builds a native binary with
`rustc -O` against runtime/hto_rt.rs, and replays the same event logs through
each generated `StreamEngine` in live mode. The replays, the comparisons and
the real day are check_cpp_live's own: every row must match pandas, come out
on the same push as in the Python streaming backend, never be stamped after
the clock, and, for cross-sectional rows, never come out before the
watermark has reached them. The same programs are replayed again with each
row delayed by up to a lateness (scripts/check_late_rows.py), and every row
must still match pandas and come out on the Python engine's push. The binary
also checks the API: an out-of-order push is refused, an explicit `advance`
at a bar boundary releases `present` and `top`, a push after `flush` is
refused, and a row later than the lateness is refused.

    python3 scripts/check_rust_live.py                 # invented panels
    python3 scripts/check_rust_live.py --only-real-day # the 200-stock day
"""

import argparse
import os
import shutil
import subprocess
import sys

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT)
sys.path.insert(0, os.path.join(ROOT, "scripts"))

import check_cpp_live as ccl  # noqa: E402
from check_ocaml_panels import BETA, BETA_FEATURES, MANY, MANY_FEATURES  # noqa: E402
from hitherto import emit_rust  # noqa: E402

RS_MAIN_HEAD = r'''
extern crate many_stocks;
extern crate market_beta;
extern crate live_ops;
extern crate extra_ops;

use std::fs::File;
use std::io::{BufReader, BufWriter, Read, Write};
use std::time::Instant;

struct RawEvent { ts: i64, input: u8, sym: String, value: f64 }

fn rd<const N: usize>(r: &mut BufReader<File>) -> [u8; N] {
    let mut b = [0u8; N];
    r.read_exact(&mut b).unwrap();
    b
}

fn read_events(path: &str) -> Vec<RawEvent> {
    let mut r = BufReader::new(File::open(path).unwrap());
    let n = u64::from_le_bytes(rd::<8>(&mut r));
    let mut out = Vec::with_capacity(n as usize);
    for _ in 0..n {
        let ts = i64::from_le_bytes(rd::<8>(&mut r));
        let input = rd::<1>(&mut r)[0];
        let slen = u16::from_le_bytes(rd::<2>(&mut r)) as usize;
        let mut sb = vec![0u8; slen];
        r.read_exact(&mut sb).unwrap();
        let value = f64::from_le_bytes(rd::<8>(&mut r));
        out.push(RawEvent { ts, input, sym: String::from_utf8(sb).unwrap(), value });
    }
    out
}

struct TimedRow { sym: String, ts: i64, value: f64, idx: i64 }

fn write_timed_out(path: &str, cols: &[Vec<TimedRow>]) {
    let mut w = BufWriter::new(File::create(path).unwrap());
    for col in cols {
        w.write_all(&(col.len() as u64).to_le_bytes()).unwrap();
        for r in col {
            w.write_all(&(r.sym.len() as u16).to_le_bytes()).unwrap();
            w.write_all(r.sym.as_bytes()).unwrap();
            w.write_all(&r.ts.to_le_bytes()).unwrap();
            w.write_all(&(r.value.to_bits() as i64).to_le_bytes()).unwrap();
            w.write_all(&r.idx.to_le_bytes()).unwrap();
        }
    }
    w.flush().unwrap();
}
'''

RS_REPLAY = r'''
fn replay_@CRATE@(dir: &str, in_name: &str, out_name: &str, lateness: i64) {
    let events = read_events(&format!("{}/{}", dir, in_name));
    let mut eng = @CRATE@::StreamEngine::new(true);
    if lateness > 0 { eng.set_lateness(lateness).unwrap(); }
    let t0 = Instant::now();
    let mut cols: Vec<Vec<TimedRow>> = (0..@NCOLS@).map(|_| Vec::new()).collect();
    for (i, e) in events.iter().enumerate() {
@DISPATCH@
        let idx = i as i64;
@DRAIN@
    }
    eng.flush();
    {
        let idx = -1i64;
@DRAIN@
    }
    let secs = t0.elapsed().as_secs_f64();
    write_timed_out(&format!("{}/{}", dir, out_name), &cols);
    println!("{}: {} rows live in {:.4}s", in_name, events.len(), secs);
}
'''

DISPATCH = {
    "many": """        if e.input == 0 { eng.push_mid_by_name(&e.sym, e.ts, e.value).unwrap(); }
        else if e.input == 1 { eng.push_flow_by_name(&e.sym, e.ts, e.value).unwrap(); }
        else { eng.push_index(e.ts, e.value).unwrap(); }""",
    "beta": """        if e.input == 0 { eng.push_mid_by_name(&e.sym, e.ts, e.value).unwrap(); }
        else { eng.push_index(e.ts, e.value).unwrap(); }""",
    "extra": """        if e.input == 0 { eng.push_mid_by_name(&e.sym, e.ts, e.value).unwrap(); }
        else if e.input == 1 { eng.push_flow_by_name(&e.sym, e.ts, e.value).unwrap(); }
        else if e.input == 2 { eng.push_index(e.ts, e.value).unwrap(); }
        else { eng.push_univ_by_name(&e.sym, e.ts).unwrap(); }""",
}

# Compute only, best of three: once with symbols interned before the clock
# starts, once looking each one up by name.
RS_BENCH = r'''
fn bench_real(dir: &str) {
    let events = read_events(&format!("{}/real_events.bin", dir));
    let n = events.len() as f64;
    let mut best_id = f64::INFINITY;
    let mut best_sv = f64::INFINITY;
    for _ in 0..3 {
        let mut eng = many_stocks::StreamEngine::new(true);
        let ids: Vec<u32> = events.iter().map(|e| eng.intern(&e.sym)).collect();
        let mut rows = 0usize;
        let t0 = Instant::now();
        for (e, &id) in events.iter().zip(ids.iter()) {
            if e.input == 0 { eng.push_mid(id, e.ts, e.value).unwrap(); }
            else if e.input == 1 { eng.push_flow(id, e.ts, e.value).unwrap(); }
            else { eng.push_index(e.ts, e.value).unwrap(); }
            rows += eng.momentum().len() + eng.relative().len() + eng.strength().len();
        }
        eng.flush();
        let secs = t0.elapsed().as_secs_f64();
        if secs < best_id { best_id = secs; }
        assert!(rows > 0);

        let mut eng = many_stocks::StreamEngine::new(true);
        let t0 = Instant::now();
        for e in events.iter() {
            if e.input == 0 { eng.push_mid_by_name(&e.sym, e.ts, e.value).unwrap(); }
            else if e.input == 1 { eng.push_flow_by_name(&e.sym, e.ts, e.value).unwrap(); }
            else { eng.push_index(e.ts, e.value).unwrap(); }
        }
        eng.flush();
        let secs = t0.elapsed().as_secs_f64();
        if secs < best_sv { best_sv = secs; }
    }
    println!("BENCH_REAL_ID: {} events, best={:.6}s ({:.1} ns/event, {:.0} events/s)",
             events.len(), best_id, best_id * 1e9 / n, n / best_id);
    println!("BENCH_REAL_SV: {} events, best={:.6}s ({:.1} ns/event, {:.0} events/s)",
             events.len(), best_sv, best_sv * 1e9 / n, n / best_sv);
}
'''

RS_API_TEST = r'''
fn test_live_api() {
    // An out-of-order push is refused in live mode.
    {
        let mut eng = many_stocks::StreamEngine::new(true);
        eng.push_mid_by_name("AAPL", 2000000000, 100.0).unwrap();
        assert!(eng.push_mid_by_name("MSFT", 1500000000, 200.0).is_err(), "out-of-order push not refused");
    }
    // An explicit advance at an exact bar boundary releases present and top.
    {
        let mut eng = many_stocks::StreamEngine::new(false);
        eng.push_mid_by_name("AAPL", 500000000, 100.0).unwrap();
        eng.push_mid_by_name("MSFT", 600000000, 200.0).unwrap();
        eng.push_flow_by_name("AAPL", 500000000, 10.0).unwrap();
        eng.push_flow_by_name("MSFT", 600000000, 20.0).unwrap();
        assert!(eng.relative().is_empty() && eng.strength().is_empty());
        eng.advance(1000000000).unwrap();
        assert_eq!(eng.relative().len(), 2);
        assert_eq!(eng.strength().len(), 2);
        let (mut a, mut m) = (f64::NAN, f64::NAN);
        for r in eng.strength() {
            if eng.symbol_name(r.sym) == "AAPL" { a = r.value; }
            if eng.symbol_name(r.sym) == "MSFT" { m = r.value; }
        }
        assert!(a < m, "ranked strength");
        eng.push_mid_by_name("AAPL", 1500000000, 102.0).unwrap();
        eng.push_mid_by_name("MSFT", 1600000000, 202.0).unwrap();
        eng.advance(2000000000).unwrap();
        assert_eq!(eng.relative().len(), 2);
        let (mut a, mut m) = (f64::NAN, f64::NAN);
        for r in eng.relative() {
            if eng.symbol_name(r.sym) == "AAPL" { a = r.value; }
            if eng.symbol_name(r.sym) == "MSFT" { m = r.value; }
        }
        assert!(a > 0.0 && m < 0.0, "relative after advance");
        eng.flush();
        assert!(eng.push_mid_by_name("AAPL", 3000000000, 103.0).is_err(), "push after flush not refused");
        assert!(eng.advance(4000000000).is_err(), "advance after flush not refused");
    }
    // Lateness: a row up to the lateness late is held, one later is refused,
    // and the lateness is fixed once a row is pushed.
    {
        let mut eng = many_stocks::StreamEngine::new(true);
        assert!(eng.set_lateness(-1).is_err(), "a negative lateness was taken");
        eng.set_lateness(1000000000).unwrap();
        assert_eq!(eng.lateness(), 1000000000);
        eng.push_mid_by_name("AAPL", 2000000000, 100.0).unwrap();
        eng.push_mid_by_name("MSFT", 1000000000, 200.0).unwrap();
        assert!(eng.push_mid_by_name("MSFT", 999999999, 200.0).is_err(), "a row later than the lateness was taken");
        assert!(eng.set_lateness(0).is_err(), "the lateness changed after a push");
    }
    // advance lets held rows up to its watermark in; then a row before one
    // that went in is refused, though it is within the lateness.
    {
        let mut eng = many_stocks::StreamEngine::new(true);
        eng.set_lateness(1000000000).unwrap();
        eng.push_mid_by_name("AAPL", 5000000000, 100.0).unwrap();
        eng.push_mid_by_name("MSFT", 4500000000, 200.0).unwrap();
        eng.advance(4800000000).unwrap();
        assert!(eng.push_mid_by_name("AAPL", 4200000000, 100.0).is_err(), "a row before one that advance let in was taken");
    }
    println!("live API checks passed (out-of-order refusal + explicit advance + post-flush guard + lateness)");
}

fn main() {
    let args: Vec<String> = std::env::args().collect();
    let dir = args.get(1).cloned().unwrap_or(".".to_string());
    let mode = args.get(2).cloned().unwrap_or("invented".to_string());
    if mode == "real" {
        let mut lateness = 0i64;
        for a in args.iter().skip(3) {
            if a == "bench" { bench_real(&dir); }
            if let Some(v) = a.strip_prefix("late=") { lateness = v.parse().unwrap(); }
        }
        replay_many_stocks(&dir, "real_events.bin", "real_out.bin", lateness);
        return;
    }
    test_live_api();
    for seed in [7, 8, 9, 10, 11].iter() {
        replay_many_stocks(&dir, &format!("many_s{}_events.bin", seed), &format!("many_s{}_out.bin", seed), 0);
    }
    replay_market_beta(&dir, "beta_events.bin", "beta_out.bin", 0);
    replay_live_ops(&dir, "live_ops_events.bin", "live_ops_out.bin", 0);
    replay_extra_ops(&dir, "extra_ops_events.bin", "extra_ops_out.bin", 0);
    // The same programs again, each row delayed by up to the lateness.
    for a in args.iter().skip(3) {
        let l: i64 = a.parse().unwrap();
        let p = format!("late{}_", a);
        for seed in [7, 8, 9, 10, 11].iter() {
            replay_many_stocks(&dir, &format!("{}many_s{}_events.bin", p, seed),
                               &format!("{}many_s{}_out.bin", p, seed), l);
        }
        replay_market_beta(&dir, &format!("{}beta_events.bin", p), &format!("{}beta_out.bin", p), l);
        replay_live_ops(&dir, &format!("{}live_ops_events.bin", p), &format!("{}live_ops_out.bin", p), l);
        replay_extra_ops(&dir, &format!("{}extra_ops_events.bin", p), &format!("{}extra_ops_out.bin", p), l);
    }
}
'''

PROGRAMS = [
    # crate, features, stream features, how inputs are pushed
    ("many_stocks", MANY_FEATURES, set(), "many"),
    ("market_beta", BETA_FEATURES, set(), "beta"),
    ("live_ops", ccl.LIVE_OPS_FEATURES, ccl.LIVE_OPS_STREAM_FEATURES, "many"),
    ("extra_ops", ccl.EXTRA_OPS_FEATURES, ccl.EXTRA_OPS_STREAM_FEATURES, "extra"),
]


def find_rustc():
    path = shutil.which("rustc") or os.path.expanduser("~/.cargo/bin/rustc")
    if not os.path.exists(path):
        raise RuntimeError("No rustc compiler found")
    return path


def rustc_banner(rustc):
    out = subprocess.run([rustc, "--version"], capture_output=True, text=True).stdout.strip()
    return f"{out}, rustc -O"


def drain_code(features, stream_feats):
    lines = []
    for i, name in enumerate(features):
        getter = emit_rust._rs_getter(name)
        if name in stream_feats:
            lines.append(
                f"        for e in eng.{getter}().iter() {{ cols[{i}].push(TimedRow {{ sym: String::new(), "
                f"ts: e.ts, value: e.value, idx }}); }}")
        else:
            lines.append(
                f"        for e in eng.{getter}().iter() {{ let sym = eng.symbol_name(e.sym).to_string(); "
                f"cols[{i}].push(TimedRow {{ sym, ts: e.ts, value: e.value, idx }}); }}")
    return "\n".join(lines)


def build_rust_binary(rustc, tmp):
    shutil.copy2(os.path.join(ROOT, "runtime", "hto_rt.rs"), os.path.join(tmp, "hto_rt.rs"))
    with open(MANY, encoding="utf-8") as f:
        many_src = f.read()
    with open(BETA, encoding="utf-8") as f:
        beta_src = f.read()
    sources = {
        "many_stocks": many_src,
        "market_beta": beta_src,
        "live_ops": ccl.LIVE_OPS_SRC,
        "extra_ops": ccl.EXTRA_OPS_SRC,
    }
    externs = []
    for crate, src in sources.items():
        code = emit_rust.compile_text(src, f"{crate}.hto")
        assert "pub struct StreamEngine" in code, f"{crate}: no StreamEngine"
        with open(os.path.join(tmp, f"{crate}.rs"), "w", encoding="utf-8") as f:
            f.write(code)
        rlib = os.path.join(tmp, f"lib{crate}.rlib")
        subprocess.run([rustc, "-O", "--crate-type", "lib", f"{crate}.rs", "-o", rlib], cwd=tmp, check=True)
        externs += ["--extern", f"{crate}={rlib}"]
    body = RS_MAIN_HEAD
    for crate, feats, sfeats, disp in PROGRAMS:
        body += (RS_REPLAY.replace("@CRATE@", crate).replace("@NCOLS@", str(len(feats)))
                 .replace("@DISPATCH@", DISPATCH[disp]).replace("@DRAIN@", drain_code(feats, sfeats)))
    body += RS_BENCH + RS_API_TEST
    with open(os.path.join(tmp, "rust_live_main.rs"), "w", encoding="utf-8") as f:
        f.write(body)
    exe = os.path.join(tmp, "rust_live_main")
    subprocess.run([rustc, "-O", "--edition", "2021", "rust_live_main.rs", "-o", exe] + externs,
                   cwd=tmp, check=True)
    return exe


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--real-day", action="store_true", help="also replay a 200-stock day (2020-01-30 unless --day)")
    ap.add_argument("--day", action="append", default=[],
                    help="exported day to replay (YYYY-MM-DD, may be repeated, or `all`); default 2020-01-30")
    ap.add_argument("--only-real-day", action="store_true", help="only replay the 200-stock day(s)")
    ap.add_argument("--real-py-limit", type=int, default=20000,
                    help="real-day input rows to compare push for push against Python stream (0 = full day)")
    args = ap.parse_args()
    rustc = find_rustc()
    kw = dict(build=build_rust_binary, backend="Rust", banner=rustc_banner(rustc))
    if not args.only_real_day:
        rc = ccl.run_invented(rustc, **kw)
        if rc != 0:
            return rc
    if args.real_day or args.only_real_day:
        for day in ccl.real_days(args.day):
            ccl.use_day(day)
            rc = ccl.run_real_day(rustc, py_limit=args.real_py_limit, **kw)
            if rc != 0:
                return rc
    return 0


if __name__ == "__main__":
    sys.exit(main())
