#!/usr/bin/env python3
"""End-to-end C++20 bridge & benchmark linking `itchbook::book::FastBook` +
`itchbook::tape::TapeBuilder` directly into a Hitherto-compiled C++20
`StreamEngine` (`--backend cpp` on `examples/pipeline_fill.hto`).

Measures:
  1. Combined L3 order book + Hitherto causal feature engine latency (ns/msg, ticks/s).
  2. Standalone Hitherto C++20 `StreamEngine` latency (ns/tick, ticks/s).
  3. Exact row-for-row, timestamp-for-timestamp, NaN-for-NaN parity against
     Hitherto's pandas backend on the exact execution stream emitted by FastBook.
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
DEFAULT_ITCHBOOK = os.path.join(os.path.dirname(ROOT), "itchbook")
sys.path.insert(0, ROOT)
sys.path.insert(0, os.path.join(ROOT, "runtime"))

import hitherto  # noqa: E402

BRIDGE_CPP = r'''
#include <chrono>
#include <cstdint>
#include <cstdio>
#include <fstream>
#include <memory>
#include <vector>

#include "itchbook/book/fast_book.hpp"
#include "itchbook/tape/builder.hpp"
#include "pipeline_fill.hpp"

using namespace itchbook;

struct CapturedInputs {
  std::vector<std::int64_t> mid_ts, flow_ts;
  std::vector<double> mid_val, flow_val;
};

struct CapturedOutputs {
  std::vector<std::int64_t> mom_ts, imb_ts;
  std::vector<double> mom_val, imb_val;
};

static void write_stream(std::ofstream& f, const std::vector<std::int64_t>& ts,
                         const std::vector<double>& val) {
  std::uint64_t n = ts.size();
  f.write(reinterpret_cast<const char*>(&n), 8);
  f.write(reinterpret_cast<const char*>(ts.data()), static_cast<std::streamsize>(n * 8));
  f.write(reinterpret_cast<const char*>(val.data()), static_cast<std::streamsize>(n * 8));
}

int main(int argc, char** argv) {
  const std::string out_path = argc > 1 ? argv[1] : "bridge_out.bin";
  const std::size_t n_cycles = argc > 2 ? std::stoull(argv[2]) : 250000ULL;

  // Deterministic L3 ITCH workload (1 locate, resting book + adds/executes/cancels)
  constexpr book::Locate kLoc = 1;
  constexpr std::int64_t kStartTs = INT64_C(34200000000000);  // 09:30:00 in ns

  // The book is built by the caller, so its one-time allocation (65,536 symbol
  // books and the order index) is not inside the timed region.
  auto run_end_to_end = [&](book::FastBook& bk, bool capture, CapturedInputs* cin, CapturedOutputs* cout,
                            std::size_t& book_msgs, std::size_t& feature_ticks, std::size_t& crossed) {
    hitherto_gen::StreamEngine eng;
    book_msgs = 0;
    feature_ticks = 0;
    crossed = 0;

    auto sink = [&](const tape::TapeRecord& r) {
      if (r.phase != tape::kRegular || r.bid_px == 0 || r.ask_px == 0 || r.sign == 0) return;
      if (r.bid_px >= r.ask_px) ++crossed;
      const auto ts = static_cast<std::int64_t>(r.ts);
      const double mid = 0.5 * (static_cast<double>(r.bid_px) + static_cast<double>(r.ask_px)) * 1e-4;
      const double flow = static_cast<double>(r.sign) * static_cast<double>(r.shares);
      if (capture && cin) {
        cin->mid_ts.push_back(ts);
        cin->mid_val.push_back(mid);
        cin->flow_ts.push_back(ts);
        cin->flow_val.push_back(flow);
      }
      eng.push_mid(ts, mid);
      if (capture && cout) {
        for (const auto& e : eng.momentum()) { cout->mom_ts.push_back(e.ts); cout->mom_val.push_back(e.value); }
        for (const auto& e : eng.imbalance()) { cout->imb_ts.push_back(e.ts); cout->imb_val.push_back(e.value); }
      }
      eng.push_flow(ts, flow);
      if (capture && cout) {
        for (const auto& e : eng.momentum()) { cout->mom_ts.push_back(e.ts); cout->mom_val.push_back(e.value); }
        for (const auto& e : eng.imbalance()) { cout->imb_ts.push_back(e.ts); cout->imb_val.push_back(e.value); }
      }
      feature_ticks += 2;
    };

    tape::TapeBuilder<book::FastBook, decltype(sink)> tb(bk, sink);
    tb.system_event('Q');
    tb.trading_state(kLoc, 'T');

    // Seed resting book on both sides
    std::uint64_t ref = 1;
    std::uint64_t match = 1;
    std::uint32_t seq = 0;
    std::int64_t ts = kStartTs;
    std::uint32_t px_center = 1500000;  // $150.0000 in ITCH Price(4)

    std::uint64_t state = 0x9e3779b97f4a7c15ULL;
    auto next_u64 = [&]() noexcept -> std::uint64_t {
      state ^= state >> 12;
      state ^= state << 25;
      state ^= state >> 27;
      return state * 2685821657736338717ULL;
    };

    // Seed resting depth $20 away on each side. Each cycle below adds one bid
    // and one ask around the walking centre and takes both off again, so the
    // seeded levels only stay out of the way if the walk never reaches them:
    // `crossed` counts records where it did, and the run fails if any exist.
    for (int lvl = 1; lvl <= 5; ++lvl) {
      tb.add(kLoc, ref++, 'B', 500, px_center - 200000U - static_cast<std::uint32_t>(lvl * 100));
      tb.add(kLoc, ref++, 'S', 500, px_center + 200000U + static_cast<std::uint32_t>(lvl * 100));
      book_msgs += 2;
    }

    for (std::size_t i = 0; i < n_cycles; ++i) {
      const std::uint64_t r = next_u64();
      ts += 2000000 + static_cast<std::int64_t>(r % 8000000);  // 2..10 ms between events
      const bool buy_side = (r & 1ULL) == 0;
      const int drift = static_cast<int>((r >> 1) % 3) - 1;    // -1, 0, +1 tick ($0.01)
      px_center = static_cast<std::uint32_t>(static_cast<int>(px_center) + drift * 100);

      const std::uint64_t b_ref = ref++;
      const std::uint64_t s_ref = ref++;
      const std::uint32_t bid_px = px_center - 100;
      const std::uint32_t ask_px = px_center + 100;
      const std::uint32_t qty = 100 + static_cast<std::uint32_t>((r >> 8) % 5) * 100;

      tb.add(kLoc, b_ref, 'B', qty, bid_px);
      tb.add(kLoc, s_ref, 'S', qty, ask_px);
      book_msgs += 2;

      if (buy_side) {
        tb.execute(seq++, static_cast<std::uint64_t>(ts), kLoc, s_ref, qty, match++, 'E', '-', 0);
        tb.remove(kLoc, b_ref);
      } else {
        tb.execute(seq++, static_cast<std::uint64_t>(ts), kLoc, b_ref, qty, match++, 'E', '-', 0);
        tb.remove(kLoc, s_ref);
      }
      book_msgs += 2;
    }

    eng.flush();
    if (capture && cout) {
      for (const auto& e : eng.momentum()) { cout->mom_ts.push_back(e.ts); cout->mom_val.push_back(e.value); }
      for (const auto& e : eng.imbalance()) { cout->imb_ts.push_back(e.ts); cout->imb_val.push_back(e.value); }
    }
  };

  // Capture once for parity check + standalone StreamEngine benchmark
  CapturedInputs cin;
  CapturedOutputs cout;
  std::size_t book_msgs = 0, feature_ticks = 0, crossed = 0;
  {
    auto bk = std::make_unique<book::FastBook>();
    run_end_to_end(*bk, true, &cin, &cout, book_msgs, feature_ticks, crossed);
  }
  if (crossed != 0) {
    std::fprintf(stderr, "workload crossed the book on %zu records\n", crossed);
    return 1;
  }

  // Timed runs (end-to-end: FastBook + TapeBuilder + Hitherto StreamEngine)
  double best_e2e = 1e9;
  for (int run = 0; run < 3; ++run) {
    std::size_t bm = 0, ft = 0, cr = 0;
    auto bk = std::make_unique<book::FastBook>();
    auto t0 = std::chrono::steady_clock::now();
    run_end_to_end(*bk, false, nullptr, nullptr, bm, ft, cr);
    double dt = std::chrono::duration<double>(std::chrono::steady_clock::now() - t0).count();
    if (dt < best_e2e) best_e2e = dt;
  }

  // Timed runs (standalone Hitherto StreamEngine over captured ticks)
  double best_eng = 1e9;
  volatile double sink_sum = 0.0;
  for (int run = 0; run < 3; ++run) {
    hitherto_gen::StreamEngine eng;
    double acc = 0.0;
    auto t0 = std::chrono::steady_clock::now();
    for (std::size_t i = 0; i < cin.mid_ts.size(); ++i) {
      eng.push_mid(cin.mid_ts[i], cin.mid_val[i]);
      if (!eng.momentum().empty()) acc += eng.momentum().back().value;
      eng.push_flow(cin.flow_ts[i], cin.flow_val[i]);
      if (!eng.imbalance().empty()) acc += eng.imbalance().back().value;
    }
    eng.flush();
    double dt = std::chrono::duration<double>(std::chrono::steady_clock::now() - t0).count();
    sink_sum = acc;
    if (dt < best_eng) best_eng = dt;
  }
  (void)sink_sum;

  std::printf(
      "End-to-end (itchbook FastBook + Hitherto C++20): %zu book msgs, %zu feature ticks, "
      "best=%.6fs (%.1f ns/book-msg, %.2fM msgs/s)\n",
      book_msgs, feature_ticks, best_e2e, (best_e2e * 1e9) / static_cast<double>(book_msgs),
      (static_cast<double>(book_msgs) / 1e6) / best_e2e);
  std::printf(
      "Standalone Hitherto C++20 StreamEngine: %zu ticks -> %zu momentum rows, %zu imbalance rows, "
      "best=%.6fs (%.1f ns/tick, %.2fM ticks/s)\n",
      feature_ticks, cout.mom_ts.size(), cout.imb_ts.size(), best_eng,
      (best_eng * 1e9) / static_cast<double>(feature_ticks),
      (static_cast<double>(feature_ticks) / 1e6) / best_eng);

  std::ofstream wf(out_path, std::ios::binary);
  write_stream(wf, cin.mid_ts, cin.mid_val);
  write_stream(wf, cin.flow_ts, cin.flow_val);
  write_stream(wf, cout.mom_ts, cout.mom_val);
  write_stream(wf, cout.imb_ts, cout.imb_val);
  return 0;
}
'''


def read_stream(f):
    (n,) = struct.unpack("<Q", f.read(8))
    ts = np.frombuffer(f.read(n * 8), dtype="<i8").copy()
    val = np.frombuffer(f.read(n * 8), dtype="<f8").copy()
    return ts, val


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--itchbook-dir", default=DEFAULT_ITCHBOOK)
    ap.add_argument("--cycles", type=int, default=250_000, help="L3 execution cycles (4 book msgs + 2 ticks each)")
    args = ap.parse_args()

    cxx = shutil.which("clang++") or shutil.which("g++")
    if not cxx:
        raise RuntimeError("No C++20 compiler found")
    fast_book_cpp = os.path.join(args.itchbook_dir, "src", "fast_book.cpp")
    itch_inc = os.path.join(args.itchbook_dir, "include")
    assert os.path.exists(fast_book_cpp), f"itchbook FastBook not found at {fast_book_cpp}"

    ex = os.path.join(ROOT, "examples", "pipeline_fill.hto")
    cpp_code = hitherto.compile_file(ex, backend="cpp").python

    with tempfile.TemporaryDirectory(prefix="hto-itchbook-bridge-") as tmp:
        with open(os.path.join(tmp, "pipeline_fill.hpp"), "w", encoding="utf-8") as f:
            f.write(cpp_code)
        with open(os.path.join(tmp, "bridge.cpp"), "w", encoding="utf-8") as f:
            f.write(BRIDGE_CPP.lstrip())

        exe = os.path.join(tmp, "itchbook_hitherto_bench")
        subprocess.run(
            [
                cxx, "-std=c++20", "-O3", "-ffp-contract=off", "-DNDEBUG",
                "-I", os.path.join(ROOT, "runtime"),
                "-I", itch_inc,
                "-I", tmp,
                os.path.join(tmp, "bridge.cpp"),
                fast_book_cpp,
                "-o", exe,
            ],
            check=True,
        )
        out_bin = os.path.join(tmp, "bridge_out.bin")
        subprocess.run([exe, out_bin, str(args.cycles)], check=True)

        # Verify exact parity against pandas on the exact FastBook execution stream
        with open(out_bin, "rb") as f:
            mid_ts, mid_val = read_stream(f)
            flow_ts, flow_val = read_stream(f)
            mom_ts, mom_val = read_stream(f)
            imb_ts, imb_val = read_stream(f)

        mid = pd.Series(mid_val, index=pd.DatetimeIndex(mid_ts.astype("datetime64[ns]")))
        flow = pd.Series(flow_val, index=pd.DatetimeIndex(flow_ts.astype("datetime64[ns]")))
        pd_feat = hitherto.compile_file(ex, backend="pandas").run(mid=mid, flow=flow)["features"]

        for name, cts, cval in (("momentum", mom_ts, mom_val), ("imbalance", imb_ts, imb_val)):
            ps = pd_feat[name]
            pts = ps.index.as_unit("ns").asi8
            pval = ps.to_numpy(dtype="float64", copy=False)
            assert np.array_equal(pts, cts), f"{name}: ts mismatch"
            pnan, cnan = np.isnan(pval), np.isnan(cval)
            nd = int(np.sum(pnan != cnan))
            assert nd == 0, f"{name}: {nd} NaN diffs"
            both = (~pnan) & (~cnan)
            diff = np.abs(pval[both] - cval[both]) if np.any(both) else np.array([0.0])
            rel = diff / np.maximum(np.abs(pval[both]), 1e-12) if np.any(both) else np.array([0.0])
            max_abs = float(np.max(diff))
            max_rel = float(np.max(rel))
            bit_diffs = int(np.sum(pval[both].view(np.uint64) != cval[both].view(np.uint64))) if np.any(both) else 0
            assert bit_diffs == 0, f"{name}: {bit_diffs} bit diffs (max_abs={max_abs:.3e}, max_rel={max_rel:.3e})"
            nonzero = int(np.sum(both & (pval != 0.0)))
            assert nonzero > len(pts) // 2, f"{name}: only {nonzero} non-zero rows, parity would be vacuous"
            print(f"Parity [{name:<9}]: {len(pts):,} rows ({nonzero:,} non-zero), 0 NaN diffs, "
                  f"{bit_diffs} bit diffs, max_abs={max_abs:.2e}, max_rel={max_rel:.2e}")

    print("ITCHBOOK + HITHERTO C++20 BRIDGE BENCHMARK & PARITY PASSED")
    return 0


if __name__ == "__main__":
    sys.exit(main())
