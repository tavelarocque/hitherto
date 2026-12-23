#!/usr/bin/env python3
"""Live `top`, `across`, and watermark check for the C++20 backend (`--backend cpp`).

Compiles `examples/many_stocks.hto`, `examples/market_beta.hto`, `live_ops.hto`
(covering `bar(..., at_start)`, `shift`, `move_universe`, and `across` with
`zscore`/`sum`/`count` where panel and universe watermarks differ), and
`extra_ops.hto` (covering `ewm`, expanding `zscore`/`minmax`, `neg`, math and
conditional intrinsics, `fill`, `stream - panel`, `paired` on panels/streams,
and declared `Universe` inputs) to C++20, builds a native binary with
`clang++ -O2 -std=c++20` (or `g++`), and replays them in live mode.

Requires:
  (a) after flush, the same output as pandas within 1e-9 relative, symbol by
      symbol, with identical timestamps and missing values (and matching batch
      `run(...)`);
  (b) every C++ row is emitted at the exact same push index as the same row in
      the Python streaming backend's live replay (so no bar is released early
      or late);
  (c) no row stamped after the clock, and cross-sectional rows (`relative`,
      `strength`, `vs_market`) only once the watermark has reached them;
  (d) more than 90% of cross-sectional rows released before the end, printing
      the share and median/95th lateness as `scripts/check_stream_live.py` and
      `scripts/check_ocaml_live.py` do;
  (e) live mode refuses out-of-order pushes with an exception, and explicit
      `advance(wm)` at an exact bar boundary releases `present` and `top`
      before `flush`;
  (f) with each row delayed by up to a lateness (scripts/check_late_rows.py)
      and `set_lateness` set, (a) and (b) still hold, a row later than the
      lateness is refused, and a row before one `advance` let in is refused.

Pass `--real-day` or `--only-real-day` to replay `examples/many_stocks.hto`
live on the real 200-stock NASDAQ day in `demo/data/panels/2020-01-30/`,
verify full-day pandas parity and push-for-push Python parity on the first
20,000 rows, measure compute-only ns/event (best of three), and do both
checks again with each row delayed by up to 2 s.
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
# A bar of a plain stream stamped at its start passes on the start of the
# last bar it closed. The right side's row comes a bar early and must wait
# for that watermark before it can go out alone.
feature idx_start      = shift(bar(index, 1s, last, at_start), 1s) - shift(bar(index, 1s, first), 1s)
# A plain stream's bars run to the reach of what they bar, worked out from
# the end of the sample, and not to the stream's own last row. Here `index`
# stops after ten seconds and the panels run on, so each of these has bars
# after the last row of `index`, moved, rounded up or both (docs/53).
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
    "idx_start",
    "idx_stale",
    "idx_moved",
    "idx_early",
    "idx_twice",
    "idx_both",
    "wm_new_symbol",
    "wm_trailing",
)
LIVE_OPS_STREAM_FEATURES = {"stream_at_start", "sum_prev_p", "cnt_now", "idx_start",
                            "idx_stale", "idx_moved", "idx_early", "idx_twice", "idx_both",
                            "wm_trailing"}

EXTRA_OPS_SRC = """\
input mid   : Panel[event, lag 0ms]
input flow  : Panel[event, lag 0ms]
input index : Stream[event, lag 0ms]
input univ  : Universe[bar 1s, lag 0ms]
let p_mid    = bar(mid, 1s, last)
let p_flow   = bar(flow, 1s, sum)
let s_idx    = bar(index, 1s, last)
feature ewm_m    = ewm(p_mid, 5s, mean)
feature ewm_s    = ewm(p_mid, 5s, std)
feature z_exp    = zscore(p_mid, expanding)
feature mm_exp   = minmax(p_mid, expanding)
feature math_ops = clip(log(abs(-p_mid) + 1.0) + sqrt(abs(p_flow)) + sign(p_flow) + exp(clip(p_flow / 1000.0, -2.0, 2.0)), -100.0, 100.0)
feature cond_ops = where(gt(p_mid, 60.0), 1.0, -1.0) + lt(p_mid, s_idx)
feature fill_pp  = fill(p_flow, p_mid)
feature fill_ps  = fill(p_flow, s_idx)
# A stream filled or clocked symbol by symbol from a panel gives the rows, so
# a symbol gets them from its own first row on.
feature fill_sp  = fill(s_idx, p_flow)
feature asof_sp  = asof(s_idx, p_mid)
feature sp_diff  = s_idx - p_mid
feature pp_cov   = paired(p_mid, p_flow, 10s, trailing, cov, 2)
feature sp_beta  = paired(s_idx, p_mid, 10s, trailing, beta, 2)
feature u_across = across(p_mid, univ, demean)
feature self_pp   = p_mid * p_mid - p_mid
feature self_fill = fill(p_flow, p_flow) + ge(p_mid, p_mid)
feature self_pair = paired(p_mid, p_mid, 10s, trailing, cov, 2)
feature self_ss   = s_idx * s_idx + fill(s_idx, s_idx)
"""
EXTRA_OPS_FEATURES = (
    "ewm_m",
    "ewm_s",
    "z_exp",
    "mm_exp",
    "math_ops",
    "cond_ops",
    "fill_pp",
    "fill_ps",
    "fill_sp",
    "asof_sp",
    "sp_diff",
    "pp_cov",
    "sp_beta",
    "u_across",
    "self_pp",
    "self_fill",
    "self_pair",
    "self_ss",
)
# Outputs of extra_ops that are streams; the rest are panels.
EXTRA_OPS_STREAM_FEATURES = {"self_ss"}

LIVE_MAIN_CPP = r'''
#include <chrono>
#include <cmath>
#include <cstdint>
#include <cstdio>
#include <cstring>
#include <fstream>
#include <iostream>
#include <stdexcept>
#include <string>
#include <vector>

#include "many_stocks.hpp"
#include "market_beta.hpp"
#include "live_ops.hpp"
#include "extra_ops.hpp"

struct RawEvent {
  std::int64_t ts;
  std::uint8_t input;
  std::string sym;
  double value;
};

static std::vector<RawEvent> read_events(const std::string& path) {
  std::ifstream f(path, std::ios::binary);
  if (!f) throw std::runtime_error("cannot open " + path);
  std::uint64_t n = 0;
  f.read(reinterpret_cast<char*>(&n), 8);
  std::vector<RawEvent> out;
  out.reserve(static_cast<std::size_t>(n));
  for (std::uint64_t i = 0; i < n; ++i) {
    RawEvent e{};
    std::uint16_t slen = 0;
    f.read(reinterpret_cast<char*>(&e.ts), 8);
    f.read(reinterpret_cast<char*>(&e.input), 1);
    f.read(reinterpret_cast<char*>(&slen), 2);
    e.sym.resize(slen);
    if (slen > 0) f.read(e.sym.data(), slen);
    f.read(reinterpret_cast<char*>(&e.value), 8);
    out.push_back(std::move(e));
  }
  return out;
}

// Set from the command line for the late replays; 0 replays rows as they come.
static std::int64_t g_lateness = 0;

struct TimedRow {
  std::string sym;
  std::int64_t ts;
  double value;
  std::int64_t push_idx;
};

static void write_timed_out(const std::string& path, const std::vector<std::vector<TimedRow>>& cols) {
  std::ofstream f(path, std::ios::binary);
  if (!f) throw std::runtime_error("cannot write " + path);
  for (const auto& col : cols) {
    const std::uint64_t n = static_cast<std::uint64_t>(col.size());
    f.write(reinterpret_cast<const char*>(&n), 8);
    for (const auto& r : col) {
      const std::uint16_t slen = static_cast<std::uint16_t>(r.sym.size());
      f.write(reinterpret_cast<const char*>(&slen), 2);
      if (slen > 0) f.write(r.sym.data(), slen);
      std::int64_t bits = 0;
      std::memcpy(&bits, &r.value, 8);
      f.write(reinterpret_cast<const char*>(&r.ts), 8);
      f.write(reinterpret_cast<const char*>(&bits), 8);
      f.write(reinterpret_cast<const char*>(&r.push_idx), 8);
    }
  }
}

static void append_panel(std::vector<TimedRow>& dst, const hto_rt::live::PanelBatch& src,
                         const hto_rt::live::SymTable& syms, std::int64_t pidx) {
  for (const auto& e : src) {
    dst.push_back({syms.name(e.sym), e.ts, e.value, pidx});
  }
}

static void append_stream(std::vector<TimedRow>& dst, const hto_rt::stream::Batch& src,
                          std::int64_t pidx) {
  for (const auto& e : src) {
    dst.push_back({"", e.ts, e.value, pidx});
  }
}

static void replay_many_live(const std::string& dir, const std::string& in_name,
                             const std::string& out_name, bool bench_three) {
  const auto events = read_events(dir + "/" + in_name);
  gen_many::StreamEngine eng(true);
  if (g_lateness > 0) eng.set_lateness(g_lateness);
  std::vector<std::vector<TimedRow>> cols(6);

  auto drain = [&](std::int64_t idx) {
    append_panel(cols[0], eng.momentum(), eng.symbols(), idx);
    append_panel(cols[1], eng.imbalance(), eng.symbols(), idx);
    append_panel(cols[2], eng.excess(), eng.symbols(), idx);
    append_panel(cols[3], eng.relative(), eng.symbols(), idx);
    append_panel(cols[4], eng.vs_market(), eng.symbols(), idx);
    append_panel(cols[5], eng.strength(), eng.symbols(), idx);
  };

  auto t0 = std::chrono::steady_clock::now();
  for (std::size_t i = 0; i < events.size(); ++i) {
    const auto& e = events[i];
    if (e.input == 0) eng.push_mid(e.sym, e.ts, e.value);
    else if (e.input == 1) eng.push_flow(e.sym, e.ts, e.value);
    else eng.push_index(e.ts, e.value);
    drain(static_cast<std::int64_t>(i));
  }
  eng.flush();
  drain(-1);
  double secs = std::chrono::duration<double>(std::chrono::steady_clock::now() - t0).count();
  std::printf("%s: %zu rows live in %.4fs (%.0f rows/s)\n",
              in_name.c_str(), events.size(), secs,
              static_cast<double>(events.size()) / secs);
  write_timed_out(dir + "/" + out_name, cols);

  if (bench_three) {
    // Compute-only benchmark (best of 3): both with pre-interned SymId and with string_view lookup.
    struct IdEvent {
      std::int64_t ts;
      std::uint8_t input;
      hto_rt::live::SymId sym;
      double value;
    };
    double best_id = 1e9;
    double best_sv = 1e9;
    volatile double sink = 0.0;

    for (int r = 0; r < 3; ++r) {
      gen_many::StreamEngine beng(true);
      std::vector<IdEvent> idevs;
      idevs.reserve(events.size());
      for (const auto& e : events) {
        hto_rt::live::SymId sid = (e.input < 2) ? beng.intern(e.sym) : 0U;
        idevs.push_back({e.ts, e.input, sid, e.value});
      }
      double acc = 0.0;
      auto bt0 = std::chrono::steady_clock::now();
      for (const auto& e : idevs) {
        if (e.input == 0) beng.push_mid(e.sym, e.ts, e.value);
        else if (e.input == 1) beng.push_flow(e.sym, e.ts, e.value);
        else beng.push_index(e.ts, e.value);
        if (!beng.relative().empty()) acc += beng.relative().back().value;
        if (!beng.strength().empty()) acc += beng.strength().back().value;
      }
      beng.flush();
      if (!beng.relative().empty()) acc += beng.relative().back().value;
      double dt = std::chrono::duration<double>(std::chrono::steady_clock::now() - bt0).count();
      sink = acc;
      if (dt < best_id) best_id = dt;
    }

    for (int r = 0; r < 3; ++r) {
      gen_many::StreamEngine beng(true);
      double acc = 0.0;
      auto bt0 = std::chrono::steady_clock::now();
      for (const auto& e : events) {
        if (e.input == 0) beng.push_mid(e.sym, e.ts, e.value);
        else if (e.input == 1) beng.push_flow(e.sym, e.ts, e.value);
        else beng.push_index(e.ts, e.value);
        if (!beng.relative().empty()) acc += beng.relative().back().value;
        if (!beng.strength().empty()) acc += beng.strength().back().value;
      }
      beng.flush();
      if (!beng.relative().empty()) acc += beng.relative().back().value;
      double dt = std::chrono::duration<double>(std::chrono::steady_clock::now() - bt0).count();
      sink = acc;
      if (dt < best_sv) best_sv = dt;
    }
    (void)sink;
    std::printf("BENCH_REAL_ID: %zu events, best=%.6fs (%.1f ns/event, %.0f events/s)\n",
                events.size(), best_id, (best_id * 1e9) / static_cast<double>(events.size()),
                static_cast<double>(events.size()) / best_id);
    std::printf("BENCH_REAL_SV: %zu events, best=%.6fs (%.1f ns/event, %.0f events/s)\n",
                events.size(), best_sv, (best_sv * 1e9) / static_cast<double>(events.size()),
                static_cast<double>(events.size()) / best_sv);
  }
}

static void replay_beta_live(const std::string& dir, const std::string& in_name,
                             const std::string& out_name) {
  const auto events = read_events(dir + "/" + in_name);
  gen_beta::StreamEngine eng(true);
  if (g_lateness > 0) eng.set_lateness(g_lateness);
  std::vector<std::vector<TimedRow>> cols(3);
  auto drain = [&](std::int64_t idx) {
    append_panel(cols[0], eng.exposure(), eng.symbols(), idx);
    append_panel(cols[1], eng.residual(), eng.symbols(), idx);
    append_panel(cols[2], eng.fit(), eng.symbols(), idx);
  };
  for (std::size_t i = 0; i < events.size(); ++i) {
    const auto& e = events[i];
    if (e.input == 0) eng.push_mid(e.sym, e.ts, e.value);
    else eng.push_index(e.ts, e.value);
    drain(static_cast<std::int64_t>(i));
  }
  eng.flush();
  drain(-1);
  write_timed_out(dir + "/" + out_name, cols);
  std::printf("%s: %zu rows live\n", in_name.c_str(), events.size());
}

static void replay_live_ops(const std::string& dir, const std::string& in_name,
                            const std::string& out_name) {
  const auto events = read_events(dir + "/" + in_name);
  gen_live_ops::StreamEngine eng(true);
  if (g_lateness > 0) eng.set_lateness(g_lateness);
  std::vector<std::vector<TimedRow>> cols(@LIVE_COUNT@);
  auto drain = [&](std::int64_t idx) {
@LIVE_DRAIN@
  };
  for (std::size_t i = 0; i < events.size(); ++i) {
    const auto& e = events[i];
    if (e.input == 0) eng.push_mid(e.sym, e.ts, e.value);
    else if (e.input == 1) eng.push_flow(e.sym, e.ts, e.value);
    else eng.push_index(e.ts, e.value);
    drain(static_cast<std::int64_t>(i));
  }
  eng.flush();
  drain(-1);
  write_timed_out(dir + "/" + out_name, cols);
  std::printf("%s: %zu rows live\n", in_name.c_str(), events.size());
}

static void replay_extra_ops(const std::string& dir, const std::string& in_name,
                             const std::string& out_name) {
  const auto events = read_events(dir + "/" + in_name);
  gen_extra_ops::StreamEngine eng(true);
  if (g_lateness > 0) eng.set_lateness(g_lateness);
  std::vector<std::vector<TimedRow>> cols(@EXTRA_COUNT@);
  auto drain = [&](std::int64_t idx) {
@EXTRA_DRAIN@
  };
  for (std::size_t i = 0; i < events.size(); ++i) {
    const auto& e = events[i];
    if (e.input == 0) eng.push_mid(e.sym, e.ts, e.value);
    else if (e.input == 1) eng.push_flow(e.sym, e.ts, e.value);
    else if (e.input == 2) eng.push_index(e.ts, e.value);
    else eng.push_univ(e.sym, e.ts);
    drain(static_cast<std::int64_t>(i));
  }
  eng.flush();
  drain(-1);
  write_timed_out(dir + "/" + out_name, cols);
  std::printf("%s: %zu rows live\n", in_name.c_str(), events.size());
}

static void test_live_api() {
  // 1. Out-of-order push must be refused in live mode.
  {
    gen_many::StreamEngine eng(true);
    eng.push_mid("AAPL", INT64_C(2000000000), 100.0);
    bool refused = false;
    try {
      eng.push_mid("MSFT", INT64_C(1500000000), 200.0);
    } catch (const std::invalid_argument&) {
      refused = true;
    }
    if (!refused) throw std::runtime_error("live mode did not refuse out-of-order push");
  }

  // 2. Explicit advance at an exact bar boundary releases both `present`
  //    (`relative`) and `top` (`strength`) before flush.
  {
    gen_many::StreamEngine eng2(false);
    eng2.push_mid("AAPL", INT64_C(500000000), 100.0);
    eng2.push_mid("MSFT", INT64_C(600000000), 200.0);
    eng2.push_flow("AAPL", INT64_C(500000000), 10.0);
    eng2.push_flow("MSFT", INT64_C(600000000), 20.0);
    if (!eng2.relative().empty()) throw std::runtime_error("relative emitted before watermark");
    if (!eng2.strength().empty()) throw std::runtime_error("strength emitted before watermark");

    eng2.advance(INT64_C(1000000000));
    const auto& rel1 = eng2.relative();
    if (rel1.size() != 2) {
      throw std::runtime_error("expected 2 relative rows at 1s after advance, got " +
                               std::to_string(rel1.size()));
    }
    const auto& str1 = eng2.strength();
    if (str1.size() != 2) {
      throw std::runtime_error("expected 2 strength rows at 1s after exact-boundary advance (top wm >= t), got " +
                               std::to_string(str1.size()));
    }
    double aapl_s = hto_rt::kNaN, msft_s = hto_rt::kNaN;
    for (const auto& r : str1) {
      if (eng2.symbol_name(r.sym) == "AAPL") aapl_s = r.value;
      if (eng2.symbol_name(r.sym) == "MSFT") msft_s = r.value;
    }
    if (std::isnan(aapl_s) || std::isnan(msft_s) || !(aapl_s < msft_s)) {
      throw std::runtime_error("expected ranked strength values at 1s after exact-boundary advance");
    }

    eng2.push_mid("AAPL", INT64_C(1500000000), 102.0);
    eng2.push_mid("MSFT", INT64_C(1600000000), 202.0);
    eng2.advance(INT64_C(2000000000));
    const auto& rel2 = eng2.relative();
    if (rel2.size() != 2) {
      throw std::runtime_error("expected 2 relative rows at 2s after advance, got " +
                               std::to_string(rel2.size()));
    }
    double aapl_r = hto_rt::kNaN, msft_r = hto_rt::kNaN;
    for (const auto& r : rel2) {
      if (eng2.symbol_name(r.sym) == "AAPL") aapl_r = r.value;
      if (eng2.symbol_name(r.sym) == "MSFT") msft_r = r.value;
    }
    if (!(aapl_r > 0.0 && msft_r < 0.0)) {
      throw std::runtime_error("unexpected relative values after explicit advance");
    }

    eng2.flush();
    bool refused_after_flush = false;
    try {
      eng2.push_mid("AAPL", INT64_C(3000000000), 103.0);
    } catch (const std::runtime_error&) {
      refused_after_flush = true;
    }
    if (!refused_after_flush) throw std::runtime_error("push after flush was not refused");
  }

  // 3. Lateness: a row up to the lateness late is held, one later is refused
  //    and changes nothing, and the lateness is fixed once a row is pushed.
  {
    gen_many::StreamEngine eng3(true);
    bool refused_negative = false;
    try {
      eng3.set_lateness(-1);
    } catch (const std::invalid_argument&) {
      refused_negative = true;
    }
    if (!refused_negative) throw std::runtime_error("a negative lateness was taken");
    eng3.set_lateness(INT64_C(1000000000));
    if (eng3.lateness() != INT64_C(1000000000)) throw std::runtime_error("lateness not kept");
    eng3.push_mid("AAPL", INT64_C(2000000000), 100.0);
    eng3.push_mid("MSFT", INT64_C(1000000000), 200.0);  // exactly the lateness late: held
    bool refused_late = false;
    try {
      eng3.push_mid("MSFT", INT64_C(999999999), 200.0);
    } catch (const std::invalid_argument&) {
      refused_late = true;
    }
    if (!refused_late) throw std::runtime_error("a row later than the lateness was taken");
    bool refused_change = false;
    try {
      eng3.set_lateness(0);
    } catch (const std::runtime_error&) {
      refused_change = true;
    }
    if (!refused_change) throw std::runtime_error("the lateness changed after a push");
  }

  // 4. advance lets held rows up to its watermark in; then a row before one
  //    that went in is refused, though it is within the lateness.
  {
    gen_many::StreamEngine eng4(true);
    eng4.set_lateness(INT64_C(1000000000));
    eng4.push_mid("AAPL", INT64_C(5000000000), 100.0);
    eng4.push_mid("MSFT", INT64_C(4500000000), 200.0);
    eng4.advance(INT64_C(4800000000));
    bool refused_closed = false;
    try {
      eng4.push_mid("AAPL", INT64_C(4200000000), 100.0);
    } catch (const std::invalid_argument&) {
      refused_closed = true;
    }
    if (!refused_closed) throw std::runtime_error("a row before one that advance let in was taken");
  }

  std::printf("live API checks passed (out-of-order refusal + explicit advance + post-flush guard + lateness)\n");
}

int main(int argc, char** argv) {
  const std::string dir = argc > 1 ? argv[1] : ".";
  const std::string mode = argc > 2 ? argv[2] : "invented";
  if (mode == "real") {
    bool bench = false;
    for (int i = 3; i < argc; ++i) {
      const std::string a = argv[i];
      if (a == "bench") bench = true;
      if (a.rfind("late=", 0) == 0) g_lateness = std::stoll(a.substr(5));
    }
    replay_many_live(dir, "real_events.bin", "real_out.bin", bench);
  } else {
    test_live_api();
    for (int seed : {7, 8, 9, 10, 11}) {
      replay_many_live(dir, "many_s" + std::to_string(seed) + "_events.bin",
                       "many_s" + std::to_string(seed) + "_out.bin", false);
    }
    replay_beta_live(dir, "beta_events.bin", "beta_out.bin");
    replay_live_ops(dir, "live_ops_events.bin", "live_ops_out.bin");
    replay_extra_ops(dir, "extra_ops_events.bin", "extra_ops_out.bin");
    // The same programs again, each row delayed by up to the lateness.
    for (int i = 3; i < argc; ++i) {
      g_lateness = std::stoll(argv[i]);
      const std::string p = "late" + std::string(argv[i]) + "_";
      for (int seed : {7, 8, 9, 10, 11}) {
        replay_many_live(dir, p + "many_s" + std::to_string(seed) + "_events.bin",
                         p + "many_s" + std::to_string(seed) + "_out.bin", false);
      }
      replay_beta_live(dir, p + "beta_events.bin", p + "beta_out.bin");
      replay_live_ops(dir, p + "live_ops_events.bin", p + "live_ops_out.bin");
      replay_extra_ops(dir, p + "extra_ops_events.bin", p + "extra_ops_out.bin");
    }
    g_lateness = 0;
  }
  return 0;
}
'''


def find_cxx():
    for cand in ("clang++", "g++", "c++"):
        path = shutil.which(cand)
        if path:
            return path
    raise RuntimeError("No C++20 compiler found (clang++, g++, or c++)")


def compiler_banner(cxx):
    p = subprocess.run([cxx, "--version"], capture_output=True, text=True, check=True)
    first = p.stdout.splitlines()[0].strip() if p.stdout else cxx
    return f"{cxx} ({first})"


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


def python_live_many(rows, lateness=0):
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


def ordered_extra(mid, flow, index, univ):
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
    for sym in sorted(univ):
        for t in ns(univ[sym]).tolist():
            rows.append((t, seq, 3, sym, 0.0))
            seq += 1
    rows.sort(key=lambda r: (r[0], r[1]))
    return rows


def python_live_extra(rows, lateness=0):
    eng = hitherto.compile(EXTRA_OPS_SRC, name="extra_ops.hto", backend="stream").stream()
    eng.live = True
    eng.set_lateness(lateness)
    out = {name: {} for name in EXTRA_OPS_FEATURES}
    for idx, (t, _, code, sym, v) in enumerate(rows):
        if code == 0:
            eng.push_panel("mid", sym, t, v)
        elif code == 1:
            eng.push_panel("flow", sym, t, v)
        elif code == 2:
            eng.push("index", t, v)
        else:
            eng.push_universe("univ", sym, t)
        for name, drained in eng.drain().items():
            if name in EXTRA_OPS_STREAM_FEATURES:
                drained = {"": drained}
            for s, rr in drained.items():
                if rr:
                    out[name].setdefault(s, []).extend((rt, rv, idx) for rt, rv in rr)
    eng.flush()
    for name, drained in eng.drain().items():
        if name in EXTRA_OPS_STREAM_FEATURES:
            drained = {"": drained}
        for s, rr in drained.items():
            if rr:
                out[name].setdefault(s, []).extend((rt, rv, -1) for rt, rv in rr)
    return out


def compare_release_pushes(label, cpp_timed, py_timed, features):
    """Require identical timestamps, values within TOL, identical missingness,
    and IDENTICAL push index for every single emitted row."""
    problems = []
    n_rows = 0
    for name in features:
        syms = sorted(set(cpp_timed[name]) | set(py_timed[name]))
        for sym in syms:
            cc = cpp_timed[name].get(sym, [])
            py = py_timed[name].get(sym, [])
            n_rows += len(cc)
            if len(cc) != len(py):
                problems.append(f"{label} {name}[{sym}]: row count {len(cc)} vs python {len(py)}")
                continue
            cc_ts = np.array([t for t, _, _ in cc], dtype="int64")
            py_ts = np.array([t for t, _, _ in py], dtype="int64")
            if not np.array_equal(cc_ts, py_ts):
                problems.append(f"{label} {name}[{sym}]: timestamps differ from python stream")
                continue
            cc_idx = np.array([i for _, _, i in cc], dtype="int64")
            py_idx = np.array([i for _, _, i in py], dtype="int64")
            if not np.array_equal(cc_idx, py_idx):
                diff_pos = int(np.nonzero(cc_idx != py_idx)[0][0])
                problems.append(
                    f"{label} {name}[{sym}]: release push differs at row {diff_pos} "
                    f"(t={cc_ts[diff_pos]}): cpp push {cc_idx[diff_pos]} vs python push {py_idx[diff_pos]} "
                    f"({int(np.sum(cc_idx != py_idx))} rows differ)"
                )
                continue
            cc_v = np.array([v for _, v, _ in cc], dtype="float64")
            py_v = np.array([v for _, v, _ in py], dtype="float64")
            cn, pn = np.isnan(cc_v), np.isnan(py_v)
            if not np.array_equal(cn, pn):
                problems.append(f"{label} {name}[{sym}]: missing-value differences vs python stream")
                continue
            both = ~cn
            if np.any(both):
                a, b = py_v[both], cc_v[both]
                if not np.array_equal(np.isinf(a), np.isinf(b)):
                    problems.append(f"{label} {name}[{sym}]: infinite-value differences vs python stream")
                    continue
                fin = ~np.isinf(a)
                if np.any(fin):
                    rel = float(np.max(np.abs(a[fin] - b[fin]) / np.maximum(np.abs(a[fin]), 1e-12)))
                    if rel > TOL:
                        problems.append(f"{label} {name}[{sym}]: max rel diff vs python {rel:.3e}")
    return problems, n_rows


def build_cpp_binary(cxx, tmp):
    specs = [
        ("many_stocks.hpp", "gen_many", hitherto.compile_file(MANY, backend="cpp").python),
        ("market_beta.hpp", "gen_beta", hitherto.compile_file(BETA, backend="cpp").python),
        ("live_ops.hpp", "gen_live_ops", hitherto.compile(LIVE_OPS_SRC, name="live_ops.hto", backend="cpp").python),
        ("extra_ops.hpp", "gen_extra_ops", hitherto.compile(EXTRA_OPS_SRC, name="extra_ops.hto", backend="cpp").python),
    ]
    for hname, ns_name, code in specs:
        assert "class StreamEngine" in code, f"{hname} missing StreamEngine"
        wrapped = code.replace("namespace hitherto_gen {", f"namespace {ns_name} {{").replace(
            "}  // namespace hitherto_gen", f"}}  // namespace {ns_name}"
        )
        with open(os.path.join(tmp, hname), "w", encoding="utf-8") as f:
            f.write(wrapped)

    main_cpp = os.path.join(tmp, "live_main.cpp")
    with open(main_cpp, "w", encoding="utf-8") as f:
        def drain(features, stream_features):
            return "\n".join(
                ("    append_stream(cols[%d], eng.%s(), idx);" if name in stream_features
                 else "    append_panel(cols[%d], eng.%s(), eng.symbols(), idx);") % (i, name)
                for i, name in enumerate(features))
        f.write(LIVE_MAIN_CPP.lstrip()
                .replace("@LIVE_COUNT@", str(len(LIVE_OPS_FEATURES)))
                .replace("@LIVE_DRAIN@", drain(LIVE_OPS_FEATURES, LIVE_OPS_STREAM_FEATURES))
                .replace("@EXTRA_COUNT@", str(len(EXTRA_OPS_FEATURES)))
                .replace("@EXTRA_DRAIN@", drain(EXTRA_OPS_FEATURES, EXTRA_OPS_STREAM_FEATURES)))

    exe = os.path.join(tmp, "live_main")
    subprocess.run(
        [
            cxx, "-std=c++20", "-O2", "-ffp-contract=off",
            "-Wall", "-Wextra", "-Werror",
            "-I", os.path.join(ROOT, "runtime"),
            "-I", tmp,
            main_cpp, "-o", exe,
        ],
        check=True,
    )
    return exe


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


def live_ops_inputs():
    lmid, lflow, lindex_full = invented_panel(7)
    cut = lindex_full.index[0] + pd.Timedelta("10s")
    return lmid, lflow, lindex_full[lindex_full.index < cut]


def extra_ops_inputs():
    emid, eflow, eindex = invented_panel(7)
    # A declared bar-1s universe covering a rotating subset of symbols.
    t0 = ns(emid["AAPL"].index)[0]
    t_start = ((t0 + SEC - 1) // SEC) * SEC
    euniv = {}
    for idx_s, sym in enumerate(sorted(emid)):
        bar_ts = np.arange(t_start + idx_s * 2 * SEC, t_start + 120 * SEC, 2 * SEC, dtype="int64")
        euniv[sym] = pd.DatetimeIndex(bar_ts.astype("datetime64[ns]"))
    return emid, eflow, eindex, euniv


def run_invented(cxx, build=build_cpp_binary, backend="C++20", banner=None):
    """Replays the invented panels through the binary `build(tool, tmp)`
    makes. scripts/check_rust_live.py passes its own."""
    banner = banner or compiler_banner(cxx)
    with tempfile.TemporaryDirectory(prefix="hto-cpp-live-") as tmp:
        seed_data = {}
        for seed in ALL_SEEDS:
            mid, flow, index = live_panel(seed)
            rows = ordered_many(mid, flow, index)
            write_panel_events(os.path.join(tmp, f"many_s{seed}_events.bin"), rows)
            seed_data[seed] = (mid, flow, index, rows)

        bmid, bindex = invented_beta_panel()
        brows = ordered_beta(bmid, bindex)
        write_panel_events(os.path.join(tmp, "beta_events.bin"), brows)

        lmid, lflow, lindex = live_ops_inputs()
        lrows = ordered_many(lmid, lflow, lindex)
        write_panel_events(os.path.join(tmp, "live_ops_events.bin"), lrows)

        emid, eflow, eindex, euniv = extra_ops_inputs()
        erows = ordered_extra(emid, eflow, eindex, euniv)
        write_panel_events(os.path.join(tmp, "extra_ops_events.bin"), erows)

        import check_late_rows as clr
        late_progs = clr.programs()
        for _, tag, lseed, lrows_, _, _, _ in late_progs:
            for lateness in clr.LATENESSES:
                write_panel_events(os.path.join(tmp, f"late{lateness}_{tag}_events.bin"),
                                   clr.late_order(lrows_, lateness, lseed))

        exe = build(cxx, tmp)
        subprocess.run([exe, tmp, "invented"] + [str(x) for x in clr.LATENESSES], cwd=tmp, check=True)

        totals = {name: [0, 0] for name in CROSS}
        lags = {name: [] for name in CROSS}
        for seed in ALL_SEEDS:
            mid, flow, index, rows = seed_data[seed]
            cc_timed = read_timed_out(os.path.join(tmp, f"many_s{seed}_out.bin"), MANY_FEATURES)
            cc_plain = strip_idx(cc_timed)
            expected = hitherto.compile_file(MANY, backend="pandas").run(
                mid=mid, flow=flow, index=index
            )["features"]
            problems, n_rows = check_against(f"pandas seed {seed}", cc_plain, expected, MANY_FEATURES)
            assert not problems, f"seed {seed} pandas diff: {problems[:5]}"

            py_timed = python_live_many(rows)
            p_push, _ = compare_release_pushes(f"many seed {seed}", cc_timed, py_timed, MANY_FEATURES)
            assert not p_push, f"seed {seed} push-parity diff: {p_push[:5]}"

            clocks, wms = compute_clock_and_wm(rows)
            for name in MANY_FEATURES:
                for sym, rlist in cc_timed[name].items():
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

        beta_cc = read_timed_out(os.path.join(tmp, "beta_out.bin"), BETA_FEATURES)
        beta_exp = hitherto.compile_file(BETA, backend="pandas").run(mid=bmid, index=bindex)["features"]
        p_bp, n_beta = check_against("pandas market_beta", strip_idx(beta_cc), beta_exp, BETA_FEATURES)
        assert not p_bp, f"market_beta pandas diff: {p_bp[:5]}"
        beta_py = python_live_beta(brows)
        p_bs, _ = compare_release_pushes("market_beta", beta_cc, beta_py, BETA_FEATURES)
        assert not p_bs, f"market_beta push-parity diff: {p_bs[:5]}"
        b_live = sum(
            1 for f in BETA_FEATURES for rr in beta_cc[f].values() for _, _, i in rr if i >= 0
        )
        print(
            "  market_beta: %s feature rows match pandas & python-stream push-for-push (%5.1f%% released before flush)"
            % (format(n_beta, ","), 100 * b_live / n_beta)
        )

        lo_cc = read_timed_out(os.path.join(tmp, "live_ops_out.bin"), LIVE_OPS_FEATURES)
        lo_exp_raw = hitherto.compile(LIVE_OPS_SRC, name="live_ops.hto", backend="pandas").run(
            mid=lmid, flow=lflow, index=lindex
        )["features"]
        lo_exp = {
            f: ({"": lo_exp_raw[f]} if f in LIVE_OPS_STREAM_FEATURES else lo_exp_raw[f])
            for f in LIVE_OPS_FEATURES
        }
        p_lp, n_lo = check_against("pandas live_ops", strip_idx(lo_cc), lo_exp, LIVE_OPS_FEATURES)
        assert not p_lp, f"live_ops pandas diff: {p_lp[:5]}"
        lo_py = python_live_ops(lrows)
        p_ls, _ = compare_release_pushes("live_ops", lo_cc, lo_py, LIVE_OPS_FEATURES)
        assert not p_ls, f"live_ops push-parity diff: {p_ls[:5]}"
        print(
            "  live_ops (at_start, shift, move_universe, across zscore/sum/count): "
            "%s rows match pandas & python-stream push-for-push"
            % format(n_lo, ",")
        )

        eo_cc = read_timed_out(os.path.join(tmp, "extra_ops_out.bin"), EXTRA_OPS_FEATURES)
        eo_exp = hitherto.compile(EXTRA_OPS_SRC, name="extra_ops.hto", backend="pandas").run(
            mid=emid, flow=eflow, index=eindex, univ=euniv
        )["features"]
        eo_exp = {f: ({"": eo_exp[f]} if f in EXTRA_OPS_STREAM_FEATURES else eo_exp[f]) for f in EXTRA_OPS_FEATURES}
        p_ep, n_eo = check_against("pandas extra_ops", strip_idx(eo_cc), eo_exp, EXTRA_OPS_FEATURES)
        assert not p_ep, f"extra_ops pandas diff: {p_ep[:5]}"
        eo_py = python_live_extra(erows)
        p_es, _ = compare_release_pushes("extra_ops", eo_cc, eo_py, EXTRA_OPS_FEATURES)
        assert not p_es, f"extra_ops push-parity diff: {p_es[:5]}"
        print(
            "  extra_ops (ewm, zscore/minmax, math/cond, fill, stream-panel, paired, input_universe): "
            "%s rows match pandas & python-stream push-for-push"
            % format(n_eo, ",")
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
        "%s live verified (%s): pandas parity + exact push-index parity with Python stream "
        "on %d many_stocks seeds (one with shared timestamps), market_beta, live_ops, and extra_ops, "
        "in time order and with late rows"
        % (backend, banner, len(ALL_SEEDS))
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


def run_real_day(cxx, py_limit=20000, build=build_cpp_binary, backend="C++20", banner=None):
    banner = banner or compiler_banner(cxx)
    if not os.path.exists(os.path.join(REAL_DATA_DIR, "mid.parquet")):
        print(f"real-day skipped: demo/data/panels/{REAL_DAY}/ not present")
        return 2

    mid, flow, index = load_real_day()
    rows = ordered_many(mid, flow, index)
    print(f"real day {REAL_DAY}: {len(mid)} symbols, {len(rows):,} input rows ({banner})")

    with tempfile.TemporaryDirectory(prefix="hto-cpp-live-real-") as tmp:
        write_panel_events(os.path.join(tmp, "real_events.bin"), rows)
        exe = build(cxx, tmp)

        subprocess.run([exe, tmp, "real", "bench"], cwd=tmp, check=True)
        cc_timed = read_timed_out(os.path.join(tmp, "real_out.bin"), MANY_FEATURES)

        t0 = time.perf_counter()
        expected = hitherto.compile_file(MANY, backend="pandas").run(
            mid=mid, flow=flow, index=index
        )["features"]
        pd_secs = time.perf_counter() - t0
        problems, n_rows = check_against("real-day pandas", strip_idx(cc_timed), expected, MANY_FEATURES)
        if problems:
            for p in problems[:10]:
                print("DIFF", p)
            print(f"REAL-DAY PANDAS CHECK FAILED: {len(problems)} differences")
            return 1
        print(f"  full day: {n_rows:,} {backend} live feature rows match pandas within {TOL:g} relative (pandas {pd_secs:.2f}s)")

        clocks, wms = compute_clock_and_wm(rows)
        for name in CROSS:
            live = total = 0
            lags = []
            for sym, rlist in cc_timed[name].items():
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

        slice_rows = rows if py_limit <= 0 or py_limit >= len(rows) else rows[:py_limit]
        if len(slice_rows) == len(rows):
            cc_slice = cc_timed
        else:
            write_panel_events(os.path.join(tmp, "real_events.bin"), slice_rows)
            subprocess.run([exe, tmp, "real"], cwd=tmp, check=True)
            cc_slice = read_timed_out(os.path.join(tmp, "real_out.bin"), MANY_FEATURES)

        t0 = time.perf_counter()
        py_slice = python_live_many(slice_rows)
        py_secs = time.perf_counter() - t0
        p_push, n_slice = compare_release_pushes("real-day slice", cc_slice, py_slice, MANY_FEATURES)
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
        cc_late = read_timed_out(os.path.join(tmp, "real_out.bin"), MANY_FEATURES)
        p_push, n_ls = compare_release_pushes("real-day late slice", cc_late,
                                              python_live_many(late_slice, REAL_LATENESS), MANY_FEATURES)
        if p_push:
            for p in p_push[:10]:
                print("DIFF", p)
            print(f"REAL-DAY LATE PUSH-PARITY FAILED: {len(p_push)} differences")
            return 1
        print(f"  the same delays on {len(slice_rows):,} real input rows: {n_ls:,} feature rows match "
              f"Python stream push-for-push")

    print(
        f"{backend} real-day live verified on {REAL_DAY} ({banner}): {n_rows:,} feature rows across {len(mid)} stocks "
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
    cxx = find_cxx()
    if not args.only_real_day:
        rc = run_invented(cxx)
        if rc != 0:
            return rc
    if args.real_day or args.only_real_day:
        for day in real_days(args.day):
            use_day(day)
            rc = run_real_day(cxx, py_limit=args.real_py_limit)
            if rc != 0:
                return rc
    return 0


if __name__ == "__main__":
    sys.exit(main())
