#!/usr/bin/env python3
"""Every operator of the Rust and C++20 batch backends against pandas.

`scripts/check_ir_and_rust.py` and `scripts/check_cpp_backend.py` run a
handful of programs through `rustc -O` and the C++ compiler. This runs
five more through both, chosen so that between them every operator is
called: every `bar` and `rolling` aggregation, both window modes and both
bar stamps, every `across` mode, `top`, `present`, `ever` and a declared
universe, `shift` of panels, streams and universes, `ewm`, `zscore` and
`minmax` in both modes, `asof` both ways, `fill`, arithmetic with numbers
on either side, the math and comparison intrinsics, `paired` trailing and
centred, `as_of` and `latest_revision` on a bitemporal input with
revisions, and `where` and `clip` with every mix of numbers, streams and
panels the checker accepts (two streams and two panels, so that which one
a number is spread over matters).

Each program is compiled once per backend, and run on several invented
inputs: three of `invented_panel` and one with every time snapped to
100 ms, so that many rows of different symbols share a timestamp. Every
output must have the same timestamps and missing values as pandas, symbol
by symbol, and values within 1e-9 relative. Outputs other than those in
NOT_BIT_EXACT must also be identical to the last bit.

The mixes are also run through the Polars backend, and through the Python
streaming backend for the mixes it accepts; the others must be refused
with a message.

`--only rust` or `--only cpp` runs one native backend, and `--only python`
only the mixes in Polars and the Python streaming backend.
"""

import argparse
import itertools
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
sys.path.insert(0, os.path.join(ROOT, "scripts"))

import hitherto  # noqa: E402
from hitherto.emit_cpp import _cpp_ident  # noqa: E402
from hitherto.emit_rust import _rs_ident  # noqa: E402
from check_cpp_live import EXTRA_OPS_SRC, LIVE_OPS_SRC  # noqa: E402
from check_ir_and_rust import (  # noqa: E402
    RS_IO_HELPERS,
    find_rustc,
    read_panel_bin,
    read_stream_bin,
    write_panel_bin,
    write_stream_bin,
)
import check_ocaml_panels  # noqa: E402
from check_ocaml_panels import compare, invented_panel, ns, snapped_panel  # noqa: E402

SEC = 1_000_000_000

MORE_OPS_SRC = """\
input mid   : Panel[event, lag 0ms]
input flow  : Panel[event, lag 0ms]
input index : Stream[event, lag 0ms]
let p_mid  = bar(mid, 1s, last)
let s_idx  = bar(index, 1s, last)
let s_prev = shift(s_idx, 1s)
# `gap` is missing wherever |flow| is 50, so windows of it have missing
# values; `cnt` is small whole numbers, so `top` meets ties and `across`
# meets symbols whose values are all the same; log(p_mid - 75) is missing
# throughout for the symbols priced below 75, so `ever` must leave them out;
# log(s_idx - 300) is missing about half the time, and is filled from a
# stream that has no row in its first seconds.
feature r_sum    = rolling(mid, 5s, trailing, sum)
feature r_mean3  = rolling(flow, 10s, trailing, mean, 3)
feature r_std    = rolling(p_mid, 10s, trailing, std, 2)
feature r_min    = rolling(mid, 5s, trailing, min)
feature r_max    = rolling(mid, 5s, trailing, max)
feature r_first  = rolling(flow, 5s, trailing, first)
feature r_last   = rolling(flow, 5s, trailing, last)
feature r_cnt    = rolling(flow, 5s, trailing, count)
feature b_first  = bar(flow, 2s, first)
feature b_min    = bar(mid, 2s, min)
feature b_max    = bar(mid, 2s, max)
feature b_mean   = bar(mid, 2s, mean)
feature b_std    = bar(flow, 2s, std)
feature b_cnt    = bar(flow, 2s, count)
feature rank_now = across(p_mid, present(p_mid), rank)
feature mean_top = across(p_mid, top(p_mid, 4), mean)
feature ewm_idx  = ewm(index, 3s, mean)
feature ewms_idx = ewm(s_idx, 3s, std)
feature z_idx    = zscore(s_idx, expanding)
feature mm_idx   = minmax(index, expanding)
feature neg_left = 2.0 - p_mid / 3.0
feature cmp_ss   = ge(s_idx, s_prev) + ne(s_idx, 300.0) + le(300.0, s_idx) + eq(sign(s_idx - s_prev), 0.0)
feature fill_s   = fill(s_prev, s_idx)
feature asof_ps  = asof(index, p_mid)
label   fwd_c    = rolling(mid, 4s, centred, mean)
label   fwd_cs   = rolling(s_idx, 6s, centred, std, 2)
label   fwd_a    = asof(p_mid, index, forward)
label   z_full   = zscore(p_mid, full_sample)
label   mm_full  = minmax(p_mid, full_sample)
label   ever_u   = across(p_mid, ever(p_mid), demean)
label   start_b  = bar(mid, 1s, last, at_start)
label   pc_corr  = paired(p_mid, s_idx, 6s, centred, corr, 2)
let gap  = log(abs(flow) - 60.0)
let cnt  = bar(flow, 1s, count)
feature r_first2  = rolling(gap, 5s, trailing, first, 2)
feature r_last2   = rolling(gap, 5s, trailing, last, 2)
feature r_cnt2    = rolling(gap, 5s, trailing, count, 2)
feature fill_gaps = fill(log(s_idx - 300.0), shift(across(p_mid, top(p_mid, 3), mean), 3s))
label   ever_some = across(p_mid, ever(log(p_mid - 75.0)), mean)
feature top_ties  = across(p_mid, top(cnt, 2), mean)
feature mean_same = across(cnt * 0.1, present(p_mid), mean)
# Bars run to the reach of what they bar: the end of the sample moved by a
# shift or a lead. Until docs/53 Rust and C++ ran these to the end of the
# sample itself, a shift short of pandas, and no program here had one.
feature b_moved  = bar(shift(mid, 2s), 1s, count)
label   b_lead   = bar(lead(index, 3s), 1s, count, at_start)
"""

REVISED_SRC = """\
input px  : Stream[event, lag 0ms]
input gdp : Bitemporal[event]
feature pit   = as_of(px, gdp)
feature pit_d = px - as_of(px, gdp)
label   final = latest_revision(gdp)
# The last events lie after the last row of px, and bars run on to them.
label   final_b = bar(latest_revision(gdp), 7s, count)
label   both_b  = bar(shift(latest_revision(gdp), 3s) + px, 7s, count)
"""

# The values each argument of a mix can take: a number, two streams and two
# panels on the same grid with rows at different times. A condition is a
# comparison, so that it is 1, 0 and missing.
MIX_VALUES = {
    "n": ("1.5", "1.0"),
    "z": (None, "0.0"),
    "s": ("s_idx", "gt(s_idx, shift(s_idx, 1s))"),
    "t": ("s_top", "lt(s_top, shift(s_top, 2s))"),
    "p": ("p_mid", "gt(p_mid, shift(p_mid, 1s))"),
    "q": ("p_flow", "ge(p_flow, 0.0)"),
}


def mixes_source():
    lines = [
        "input mid   : Panel[event, lag 0ms]",
        "input flow  : Panel[event, lag 0ms]",
        "input index : Stream[event, lag 0ms]",
        "let p_mid  = bar(mid, 1s, last)",
        "let p_flow = bar(flow, 1s, sum)",
        "let s_idx  = bar(index, 2s, last, at_start)",
        "let s_top  = across(p_mid, top(p_mid, 3), mean)",
    ]
    # s_idx is on a 2 s grid stamped at its start and shifted onto 1 s below,
    # so that it has rows where s_top has none and the other way round.
    lines[5] = "let s_idx  = shift(bar(index, 1s, last), 0s)"
    # A number condition is tried both true and false (n and z).
    for fn in ("where", "clip"):
        firsts = "nzstpq" if fn == "where" else "nstpq"
        for combo in itertools.product(firsts, "nstpq", "nstpq"):
            if combo[1:] == ("n", "n") and combo[0] in "nz":
                continue
            args = [MIX_VALUES[c][0] for c in combo]
            if fn == "where":
                args[0] = MIX_VALUES[combo[0]][1]
            lines.append(f"feature {fn}_{''.join(combo)} = {fn}({', '.join(args)})")
    return "\n".join(lines) + "\n"


PROGRAMS = {
    "live_ops": LIVE_OPS_SRC,
    "extra_ops": EXTRA_OPS_SRC,
    "more_ops": MORE_OPS_SRC,
    "revised": REVISED_SRC,
    "mixes": mixes_source(),
}

# Every output must agree with pandas to the last bit on every input,
# in both native backends, but these: expanding and full-sample z-scores
# (pandas' own running sums) and the centred windows, which are pandas'
# own (README, Limits). They are held to 1e-9, and `--list-exact` shows
# which outputs came out identical.
NOT_BIT_EXACT = {"z_exp", "z_idx", "z_full", "fwd_c", "fwd_cs", "pc_corr"}

# A centred spread is pandas' own: its sums slide along the series, adding
# each row as it comes in and taking it off as it leaves, and what is left
# over of rows long gone moves the spread of a window of values near 300
# by a few parts in a billion. The native runtimes add up each window
# afresh. These outputs are held to 1e-7 instead.
LOOSE = {"fwd_cs": 1e-7}

EXTRA_RS_IO = r'''
#[allow(dead_code)]
fn read_universe(r: &mut impl Read) -> hto_rt::Universe {
    let ns = read_u32(r) as usize;
    let mut u = BTreeMap::new();
    for _ in 0..ns {
        let sl = read_u32(r) as usize;
        let mut sb = vec![0u8; sl];
        r.read_exact(&mut sb).unwrap();
        let s = read_stream(r);
        u.insert(String::from_utf8(sb).unwrap(), s.ts);
    }
    u
}
#[allow(dead_code)]
fn read_bitemporal(r: &mut impl Read) -> hto_rt::Bitemporal {
    let a = read_stream(r);
    let b = read_stream(r);
    hto_rt::Bitemporal { event_ts: a.ts, known_ts: b.ts, val: b.val }
}
'''

CPP_IO = r'''
#include <cstdint>
#include <fstream>
#include <string>
#include <vector>

[[maybe_unused]] static hto_rt::Stream read_s(std::ifstream& f) {
  std::uint64_t n = 0;
  f.read(reinterpret_cast<char*>(&n), 8);
  std::vector<std::int64_t> ts(n);
  std::vector<double> val(n);
  f.read(reinterpret_cast<char*>(ts.data()), static_cast<std::streamsize>(n * 8));
  f.read(reinterpret_cast<char*>(val.data()), static_cast<std::streamsize>(n * 8));
  return hto_rt::Stream::from_vecs(std::move(ts), std::move(val));
}

[[maybe_unused]] static hto_rt::Panel read_p(std::ifstream& f) {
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

[[maybe_unused]] static hto_rt::Universe read_u(std::ifstream& f) {
  hto_rt::Panel p = read_p(f);
  hto_rt::Universe u;
  for (auto& [sym, s] : p) u.emplace(sym, s.ts);
  return u;
}

[[maybe_unused]] static hto_rt::Bitemporal read_b(std::ifstream& f) {
  hto_rt::Stream a = read_s(f);
  hto_rt::Stream b = read_s(f);
  return hto_rt::Bitemporal{a.ts, b.ts, b.val};
}

[[maybe_unused]] static void write_s(std::ofstream& f, const hto_rt::Stream& s) {
  std::uint64_t n = s.size();
  f.write(reinterpret_cast<const char*>(&n), 8);
  f.write(reinterpret_cast<const char*>(s.ts.data()), static_cast<std::streamsize>(n * 8));
  f.write(reinterpret_cast<const char*>(s.val.data()), static_cast<std::streamsize>(n * 8));
}

[[maybe_unused]] static void write_p(std::ofstream& f, const hto_rt::Panel& p) {
  std::uint32_t ns = static_cast<std::uint32_t>(p.size());
  f.write(reinterpret_cast<const char*>(&ns), 4);
  for (const auto& [sym, s] : p) {
    std::uint32_t sl = static_cast<std::uint32_t>(sym.size());
    f.write(reinterpret_cast<const char*>(&sl), 4);
    f.write(sym.data(), sl);
    write_s(f, s);
  }
}
'''


def kind_of(type_text):
    return type_text.split("[", 1)[0]


def outputs(prog):
    return list(prog.features) + list(prog.labels)


def main_rs(name, prog):
    lines = [
        f"extern crate {name};",
        f"use {name}::hto_rt;",
        RS_IO_HELPERS,
        EXTRA_RS_IO,
        "fn main() {",
        "    let args: Vec<String> = std::env::args().collect();",
        "    let mut r = BufReader::new(File::open(&args[1]).unwrap());",
    ]
    for inp in prog.inputs:
        reader = {"Stream": "read_stream", "Panel": "read_panel", "Universe": "read_universe",
                  "Bitemporal": "read_bitemporal"}[kind_of(prog.types[inp])]
        lines.append(f"    let {_rs_ident(inp)} = {reader}(&mut r);")
    args = ", ".join("&" + _rs_ident(i) for i in prog.inputs)
    lines.append(f"    let out = {name}::run({args});")
    lines.append("    let mut w = BufWriter::new(File::create(&args[2]).unwrap());")
    for out in outputs(prog):
        writer = {"Stream": "write_stream", "Panel": "write_panel"}[kind_of(prog.types[out])]
        lines.append(f"    {writer}(&mut w, &out.{_rs_ident(out)});")
    lines += ["    w.flush().unwrap();", "}"]
    return "\n".join(lines) + "\n"


def main_cpp(name, prog):
    lines = [f'#include "{name}.hpp"', CPP_IO, "int main(int argc, char** argv) {",
             "  (void)argc;", "  std::ifstream in(argv[1], std::ios::binary);"]
    for inp in prog.inputs:
        reader = {"Stream": "read_s", "Panel": "read_p", "Universe": "read_u",
                  "Bitemporal": "read_b"}[kind_of(prog.types[inp])]
        lines.append(f"  auto {_cpp_ident(inp)} = {reader}(in);")
    lines.append(f"  auto out = hitherto_gen::run({', '.join(_cpp_ident(i) for i in prog.inputs)});")
    lines.append("  std::ofstream w(argv[2], std::ios::binary);")
    for out in outputs(prog):
        writer = {"Stream": "write_s", "Panel": "write_p"}[kind_of(prog.types[out])]
        lines.append(f"  {writer}(w, out.{_cpp_ident(out)});")
    lines += ["  return 0;", "}"]
    return "\n".join(lines) + "\n"


def find_cxx():
    if os.environ.get("CXX"):
        path = shutil.which(os.environ["CXX"])
        if not path:
            raise RuntimeError("CXX=%s not found" % os.environ["CXX"])
        return path
    for cand in ("clang++", "g++", "c++"):
        path = shutil.which(cand)
        if path:
            return path
    raise RuntimeError("No C++20 compiler found (clang++, g++, or c++)")


def build_rust(tool, tmp, name, src):
    prog = hitherto.compile(src, name=f"{name}.hto", backend="rust")
    lib = os.path.join(tmp, f"{name}.rs")
    with open(lib, "w", encoding="utf-8") as f:
        f.write(prog.python)
    rlib = os.path.join(tmp, f"lib{name}.rlib")
    subprocess.run([tool, "-O", "--crate-type", "lib", lib, "-o", rlib], cwd=tmp, check=True)
    main = os.path.join(tmp, f"{name}_main.rs")
    with open(main, "w", encoding="utf-8") as f:
        f.write(main_rs(name, prog))
    exe = os.path.join(tmp, f"{name}_rs")
    subprocess.run([tool, "-O", main, "--extern", f"{name}={rlib}", "-o", exe], cwd=tmp, check=True)
    return prog, exe


def build_cpp(tool, tmp, name, src):
    prog = hitherto.compile(src, name=f"{name}.hto", backend="cpp")
    with open(os.path.join(tmp, f"{name}.hpp"), "w", encoding="utf-8") as f:
        f.write(prog.python)
    main = os.path.join(tmp, f"{name}_main.cpp")
    with open(main, "w", encoding="utf-8") as f:
        f.write(main_cpp(name, prog))
    exe = os.path.join(tmp, f"{name}_cpp")
    subprocess.run(
        [tool, "-std=c++20", "-O2", "-ffp-contract=off", "-Wall", "-Wextra", "-Werror",
         "-I", os.path.join(ROOT, "runtime"), "-I", tmp, main, "-o", exe],
        check=True,
    )
    return prog, exe


def write_universe_bin(f, u):
    keys = sorted(u)
    f.write(struct.pack("<I", len(keys)))
    for k in keys:
        kb = k.encode("utf-8")
        f.write(struct.pack("<I", len(kb)))
        f.write(kb)
        t = ns(u[k]).astype("<i8")
        f.write(struct.pack("<Q", len(t)))
        f.write(t.tobytes())
        f.write(np.zeros(len(t), dtype="<f8").tobytes())


def write_bitemporal_bin(f, df):
    write_stream_bin(f, pd.Series(np.zeros(len(df)), index=pd.DatetimeIndex(df["event_ts"])))
    write_stream_bin(f, pd.Series(df["value"].to_numpy(dtype="float64"), index=pd.DatetimeIndex(df["known_ts"])))


def declared_universe(mid):
    t0 = min(ns(s.index)[0] for s in mid.values())
    t_start = ((t0 + SEC - 1) // SEC) * SEC
    univ = {}
    for i, sym in enumerate(sorted(mid)):
        bar_ts = np.arange(t_start + i * 2 * SEC, t_start + 120 * SEC, (2 + i % 3) * SEC, dtype="int64")
        univ[sym] = pd.DatetimeIndex(bar_ts.astype("datetime64[ns]"))
    return univ


def revised_input(seed):
    """A clock stream and a bitemporal series: observations every 20 s, each
    published some seconds later and revised up to three times, some
    revisions arriving after the next observation is out, some revisions
    known at the same moment as the one before them, and one observation
    published at the same moment as the one before."""
    rng = np.random.default_rng(seed)
    base = pd.Timestamp("2020-01-30 09:30:00")
    px_t = np.cumsum(rng.integers(500_000_000, 4_000_000_000, size=300))
    px = pd.Series(100.0 + np.cumsum(rng.normal(0, 0.1, size=len(px_t))),
                   index=base + pd.to_timedelta(px_t, unit="ns"))
    rows = []
    for j in range(40):
        event = j * 20 * SEC
        known = event + int(rng.integers(1, 30)) * SEC
        if j == 7:
            known = max(rows[-1][1], event)
        value = float(rng.normal(2.0, 0.5))
        rows.append((event, known, value))
        for _ in range(int(rng.integers(0, 4))):
            # Now and then a revision known at the same moment as the one
            # before it, which must win, being later in the input.
            if rng.random() > 0.25:
                known += int(rng.integers(1, 60)) * SEC
            value += float(rng.normal(0, 0.2))
            rows.append((event, known, value))
    rows.sort(key=lambda r: (r[1], r[0]))  # stable: two revisions known together keep their order
    df = pd.DataFrame({
        "event_ts": base + pd.to_timedelta([r[0] for r in rows], unit="ns"),
        "known_ts": base + pd.to_timedelta([r[1] for r in rows], unit="ns"),
        "value": [r[2] for r in rows],
    })
    return px, df


def inputs_for(name, prog):
    if name == "revised":
        out = []
        for seed in (3, 4, 5):
            px, gdp = revised_input(seed)
            out.append((f"seed {seed}", {"px": px, "gdp": gdp}))
        return out
    out = []
    panels = [(f"seed {s}", invented_panel(s)) for s in (7, 8, 9)]
    panels.append(("seed 11 snapped to 100 ms", snapped_panel(11)))
    for label, (mid, flow, index) in panels:
        if name == "mixes":
            # Panels whose symbols differ, so that `where` and `clip` meet a
            # symbol one of their panels does not have.
            flow = dict(flow)
            gone = sorted(flow)[0]
            flow["ZZZ"] = flow.pop(gone) * 0.5
            # One symbol lists half way through. A stream beside it in
            # `where` or `clip` must not give it rows from before that.
            late = sorted(set(mid) & set(flow))[0]
            mid = dict(mid)
            for panel in (mid, flow):
                panel[late] = panel[late].iloc[len(panel[late]) // 2:]
        values = {"mid": mid, "flow": flow, "index": index}
        if "univ" in prog.inputs:
            values["univ"] = declared_universe(mid)
        out.append((label, values))
    return out


def write_inputs(path, prog, values):
    with open(path, "wb") as f:
        for inp in prog.inputs:
            kind = kind_of(prog.types[inp])
            v = values[inp]
            if kind == "Stream":
                write_stream_bin(f, v)
            elif kind == "Panel":
                write_panel_bin(f, v)
            elif kind == "Universe":
                write_universe_bin(f, v)
            else:
                write_bitemporal_bin(f, v)


def bit_identical(ref, ts, val):
    if ref is None:
        return len(ts) == 0
    rv = ref.to_numpy(dtype="float64")
    if not np.array_equal(ns(ref.index), ts) or len(rv) != len(val):
        return False
    # A missing value is missing whatever its bits: on x86 pandas' 0 / 0
    # gives a NaN with the sign bit set, where the runtimes write a plain
    # one. Every other value, signed zeros included, must match bit for bit.
    missing = np.isnan(rv)
    return (np.array_equal(missing, np.isnan(val))
            and np.array_equal(rv[~missing].view(np.uint64), val[~missing].view(np.uint64)))


def compare_output(where, kind, got, exp, problems):
    """got: {sym: (ts, val)}; exp: pandas Series or {sym: Series}. Returns
    (rows, identical to the last bit)."""
    if kind == "Stream":
        exp = {"": exp}
    rows, exact = 0, True
    for sym in sorted(set(got) | set(exp)):
        e = exp.get(sym)
        ts, val = got.get(sym, (np.empty(0, dtype="int64"), np.empty(0)))
        rows += len(ts)
        ref_ts = ns(e.index) if e is not None else np.empty(0, dtype="int64")
        ref_val = e.to_numpy(dtype="float64") if e is not None else np.empty(0)
        tol = check_ocaml_panels.TOL
        check_ocaml_panels.TOL = LOOSE.get(where.split()[-1], tol)
        try:
            why = compare(f"{where}[{sym}]", ref_ts, ref_val, list(zip(ts.tolist(), val.tolist())))
        finally:
            check_ocaml_panels.TOL = tol
        if why:
            problems.append(why)
        if not bit_identical(e, ts, val):
            exact = False
    return rows, exact


def run_native(backend, exe, tmp, name, prog, label, values, ref, problems, exact_seen):
    inp = os.path.join(tmp, f"{name}_{backend}_in.bin")
    out = os.path.join(tmp, f"{name}_{backend}_out.bin")
    write_inputs(inp, prog, values)
    subprocess.run([exe, inp, out], cwd=tmp, check=True)
    rows = 0
    with open(out, "rb") as f:
        for o in outputs(prog):
            kind = kind_of(prog.types[o])
            got = {"": read_stream_bin(f)} if kind == "Stream" else read_panel_bin(f)
            n, exact = compare_output(f"{backend} {name} {label} {o}", kind, got, ref[o], problems)
            rows += n
            exact_seen[o] = exact_seen.get(o, True) and exact
    return rows


def from_polars(kind, frame_or_dict):
    def one(df):
        ts = df["ts"].cast(int).to_numpy() if hasattr(df["ts"], "cast") else np.asarray(df["ts"])
        return np.asarray(ts, dtype="int64"), df["value"].to_numpy().astype("float64")
    if kind == "Stream":
        return {"": one(frame_or_dict)}
    return {k: one(v) for k, v in frame_or_dict.items()}


def check_mixes_in_python_backends(values_list, ref_list, problems):
    """The mixes through Polars, and through the Python streaming backend
    where it accepts them. Returns a line for the report."""
    src = PROGRAMS["mixes"]
    names = [o for o in hitherto.compile(src, name="mixes.hto").features]
    report = []
    try:
        import polars as pl
    except ImportError:
        pl = None
    if pl is not None:
        prog = hitherto.compile(src, name="mixes.hto", backend="polars")
        types = prog.types
        rows = 0
        for (label, values), ref in zip(values_list, ref_list):
            pv = {}
            for k, v in values.items():
                if isinstance(v, dict):
                    pv[k] = {s: pl.DataFrame({"ts": pl.Series("ts", x.index), "value": x.to_numpy(dtype="float64")})
                             for s, x in v.items()}
                else:
                    pv[k] = pl.DataFrame({"ts": pl.Series("ts", v.index), "value": v.to_numpy(dtype="float64")})
            out = prog.run(**pv)["features"]
            for o in names:
                kind = kind_of(types[o])
                got = {}
                if kind == "Stream":
                    got[""] = (ns(pd.DatetimeIndex(out[o]["ts"].to_numpy())), out[o]["value"].to_numpy().astype("float64"))
                else:
                    for s, df in out[o].items():
                        got[s] = (ns(pd.DatetimeIndex(df["ts"].to_numpy())), df["value"].to_numpy().astype("float64"))
                n, _ = compare_output(f"polars mixes {label} {o}", kind, got, ref[o], problems)
                rows += n
        report.append(f"Polars {len(names)} mixes ({rows:,} rows)")
    # The Python streaming backend takes a whole program or refuses it, so
    # each mix is compiled on its own.
    head = src.split("feature ", 1)[0]
    accepted, refused = [], []
    for line in src.splitlines():
        if not line.startswith("feature "):
            continue
        o = line.split()[1]
        one = head + line + "\n"
        try:
            sprog = hitherto.compile(one, name="mix.hto", backend="stream")
        except Exception as e:  # noqa: BLE001
            if not str(e).strip():
                problems.append(f"stream backend refused {o} without a message")
            refused.append(o)
            continue
        accepted.append(o)
        for (label, values), ref in zip(values_list, ref_list):
            out = sprog.run(**values)["features"][o]
            kind = kind_of(sprog.types[o])
            if kind == "Stream":
                got = {"": (np.array([t for t, _ in out], dtype="int64"), np.array([v for _, v in out], dtype="float64"))}
            else:
                got = {s: (np.array([t for t, _ in r], dtype="int64"), np.array([v for _, v in r], dtype="float64"))
                       for s, r in out.items()}
            compare_output(f"stream mixes {label} {o}", kind, got, ref[o], problems)
    report.append(f"Python streaming {len(accepted)} mixes, {len(refused)} refused with a message")
    return report


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--only", choices=("rust", "cpp", "python"))
    ap.add_argument("--list-exact", action="store_true")
    args = ap.parse_args()
    backends = []
    if args.only in (None, "rust"):
        backends.append(("rust", find_rustc(), build_rust))
    if args.only in (None, "cpp"):
        backends.append(("cpp", find_cxx(), build_cpp))
    problems = []
    report = []
    exact_by = {}
    with tempfile.TemporaryDirectory(prefix="hto-native-ops-") as tmp:
        shutil.copy2(os.path.join(ROOT, "runtime", "hto_rt.rs"), os.path.join(tmp, "hto_rt.rs"))
        for name, src in PROGRAMS.items():
            if args.only == "python" and name != "mixes":
                continue
            pd_prog = hitherto.compile(src, name=f"{name}.hto", backend="pandas")
            cases = inputs_for(name, pd_prog)
            refs = []
            for _, values in cases:
                r = pd_prog.run(**values)
                refs.append({**r["features"], **r["labels"]})
            for backend, tool, build in backends:
                prog, exe = build(tool, tmp, name, src)
                exact_seen = {}
                rows = 0
                for (label, values), ref in zip(cases, refs):
                    rows += run_native(backend, exe, tmp, name, prog, label, values, ref, problems, exact_seen)
                exact = {o for o, e in exact_seen.items() if e}
                exact_by[(backend, name)] = exact
                for o in sorted(set(outputs(prog)) - NOT_BIT_EXACT - exact):
                    problems.append(f"{backend} {name} {o}: not identical to pandas to the last bit")
                report.append(f"{backend} {name} ({len(outputs(prog))} outputs, {rows:,} rows, "
                              f"{len(exact)} to the last bit)")
            if name == "mixes" and args.only in (None, "python"):
                report += check_mixes_in_python_backends(cases, refs, problems)
    if args.list_exact:
        for (backend, name), exact in exact_by.items():
            print(f"    ({backend!r}, {name!r}): {sorted(exact)!r},")
    if problems:
        for p in problems[:40]:
            print("PROBLEM", p)
        print(f"{len(problems)} problems")
        return 1
    print("native operators verified against pandas: " + "; ".join(report))
    return 0


if __name__ == "__main__":
    sys.exit(main())
