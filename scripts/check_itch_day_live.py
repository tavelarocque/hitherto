#!/usr/bin/env python3
"""A real NASDAQ day, from the raw ITCH file, through the C++20 live engine.

`scripts/bench_cpp_itchbook.py` drives the compiled `StreamEngine` from an
invented workload. This script drives it from a whole NASDAQ
TotalView-ITCH 5.0 day instead, in one process:

    raw ITCH file (gzip)  ->  itchbook's parser  ->  FastBook + TapeBuilder
        ->  the export rules of scripts/export_itch.py, applied as records arrive
        ->  one StreamEngine of examples/pipeline_fill.hto for every symbol

Nothing is written to disk on the way: no tape, no Parquet. The checks:

  1. For each symbol exported for that day, the mid and flow events the
     C++ program pushed are the exported rows, timestamps and values
     identical to the bit. That is every single-stock export in demo/data/
     and every stock of the 200-stock panel in demo/data/panels/DAY/, with
     the panel's index fund (mid only, as exported). The exports read the
     tape that `itch-trades` wrote; this reads the ITCH file itself, so the
     two routes to the inputs are independent after the parser and the book.
  2. For those symbols, every feature row the live engines gave is the row
     the compiled pandas program gives on the exported files, identical to
     the bit (a missing value matches a missing value).
  3. Every symbol of the day runs, and the run fails if a symbol's
     timestamps go backwards or the stream is not clean.

It also times the day twice: once with the parser, book and tape builder
alone, and once with the export rules and every engine as well. The
difference is what the features cost on top of rebuilding the book.

Needs the raw files (MMDDYYYY.NASDAQ_ITCH50.gz, or SMMDDYY-v50.txt.gz as
NASDAQ names some days) in ~/CODE/itch-data or the folder HITHERTO_ITCH_RAW
names, itchbook checked out beside this repo (or where
HITHERTO_ITCHBOOK or --itchbook-dir says), zlib, and the exports from scripts/export_itch.py or
scripts/export_panel.py in demo/data/. Usage, from the repo root:

    python3 scripts/check_itch_day_live.py                 # every day with a raw file and an export
    python3 scripts/check_itch_day_live.py --day 2019-12-30
    python3 scripts/check_itch_day_live.py --no-timing     # skip the pass with the book alone
"""

import argparse
import glob
import json
import os
import re
import shutil
import struct
import subprocess
import sys
import tempfile

import numpy as np
import pandas as pd

HERE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.dirname(HERE)
sys.path.insert(0, ROOT)
sys.path.insert(0, os.path.join(ROOT, "runtime"))

import hitherto  # noqa: E402

RAW_DIR = os.environ.get("HITHERTO_ITCH_RAW", os.path.expanduser("~/CODE/itch-data"))
DATA_DIR = os.path.join(ROOT, "demo", "data")
PANELS_DIR = os.path.join(DATA_DIR, "panels")
DEFAULT_ITCHBOOK = os.environ.get("HITHERTO_ITCHBOOK", os.path.join(os.path.dirname(ROOT), "itchbook"))
PROGRAM = os.path.join(ROOT, "examples", "pipeline_fill.hto")
FEATURES = ("momentum", "imbalance")

BRIDGE_CPP = r'''
#include <chrono>
#include <cstdint>
#include <cstdio>
#include <cstring>
#include <fstream>
#include <memory>
#include <string>
#include <vector>

#include "itchbook/book/fast_book.hpp"
#include "itchbook/io/source.hpp"
#include "itchbook/itch/stream.hpp"
#include "itchbook/tape/builder.hpp"
#include "itchbook/tape/record.hpp"
#include "pipeline_fill.hpp"

using namespace itchbook;

struct Rows {
  std::vector<std::int64_t> ts;
  std::vector<double> val;
  void add(std::int64_t t, double v) { ts.push_back(t); val.push_back(v); }
};

struct Captured {
  std::string symbol;
  Rows mid, flow, momentum, imbalance;
};

// One symbol's state: its engine, and the records of its current timestamp,
// which become at most one mid row and one flow row once the time moves on.
struct Symbol {
  std::unique_ptr<hitherto_gen::StreamEngine> eng;
  std::int64_t cur = -1;
  bool has_mid = false, has_flow = false;
  std::uint64_t mid_sum = 0;  // bid + ask, in ITCH price units
  std::int64_t flow = 0;      // signed shares
  int capture = -1;
};

struct State {
  bool live = false;
  std::int64_t midnight = 0;  // UTC nanoseconds of midnight US Eastern
  std::vector<Symbol> sym = std::vector<Symbol>(65536);
  std::vector<Captured> cap;
  std::uint64_t records = 0, used = 0, mid_rows = 0, flow_rows = 0, out_rows = 0, engines = 0, backwards = 0;

  void collect(Symbol& s) {
    out_rows += s.eng->momentum().size() + s.eng->imbalance().size();
    if (s.capture < 0) return;
    auto& c = cap[static_cast<std::size_t>(s.capture)];
    for (const auto& e : s.eng->momentum()) c.momentum.add(e.ts, e.value);
    for (const auto& e : s.eng->imbalance()) c.imbalance.add(e.ts, e.value);
  }

  void finish_stamp(Symbol& s) {
    if (!s.has_mid && !s.has_flow) return;
    if (!s.eng) {
      s.eng = std::make_unique<hitherto_gen::StreamEngine>();
      ++engines;
    }
    const std::int64_t t = s.cur + midnight;
    if (s.has_mid) {
      const double mid = static_cast<double>(s.mid_sum) / 20000.0;
      s.eng->push_mid(t, mid);
      ++mid_rows;
      if (s.capture >= 0) cap[static_cast<std::size_t>(s.capture)].mid.add(t, mid);
      collect(s);
    }
    if (s.has_flow) {
      const double flow = static_cast<double>(s.flow);
      s.eng->push_flow(t, flow);
      ++flow_rows;
      if (s.capture >= 0) cap[static_cast<std::size_t>(s.capture)].flow.add(t, flow);
      collect(s);
    }
    s.has_mid = s.has_flow = false;
    s.mid_sum = 0;
    s.flow = 0;
  }

  // The rules of scripts/export_itch.py, one record at a time.
  void on_record(const tape::TapeRecord& r) {
    ++records;
    if (!live) return;
    if (r.phase != tape::kRegular) return;
    if ((r.flags & (tape::kOverExecute | tape::kOrphan | tape::kOperationalHalt)) != 0) return;
    if (r.tstate != 'T') return;
    if (r.type != 'E' && r.type != 'C' && r.type != 'P') return;
    ++used;
    Symbol& s = sym[r.locate];
    const auto ts = static_cast<std::int64_t>(r.ts);
    if (ts != s.cur) {
      if (ts < s.cur) ++backwards;
      finish_stamp(s);
      s.cur = ts;
    }
    if (r.bid_px > 0 && r.ask_px > 0 && r.bid_px < r.ask_px) {
      s.has_mid = true;  // the last such record at a timestamp wins
      s.mid_sum = static_cast<std::uint64_t>(r.bid_px) + static_cast<std::uint64_t>(r.ask_px);
    }
    if ((r.type == 'E' || r.type == 'C') && r.sign != 0 && r.printable != 'N') {
      s.has_flow = true;
      s.flow += static_cast<std::int64_t>(r.sign) * static_cast<std::int64_t>(r.shares);
    }
  }

  void finish_day() {
    if (!live) return;
    for (auto& s : sym) {
      finish_stamp(s);
      if (s.eng) {
        s.eng->flush();
        collect(s);
      }
    }
  }
};

struct Sink {
  State* st;
  void operator()(const tape::TapeRecord& r) const { st->on_record(r); }
};

struct Handler : itch::NullHandler {
  using NullHandler::on;
  tape::TapeBuilder<book::FastBook, Sink> tb;
  State* st;
  const std::vector<std::string>* wanted;
  std::uint64_t seq = 0;

  Handler(book::FastBook& b, State* s, const std::vector<std::string>* w) : tb(b, Sink{s}), st(s), wanted(w) {}

  std::uint32_t next() { return static_cast<std::uint32_t>(seq++); }
  void on(const itch::SystemEvent& m) { next(); tb.system_event(m.event_code()); }
  void on(const itch::StockDirectory& m) {
    next();
    auto s = m.stock();
    while (!s.empty() && s.back() == ' ') s.remove_suffix(1);
    for (std::size_t i = 0; i < wanted->size(); ++i) {
      if (s == (*wanted)[i]) st->sym[m.stock_locate()].capture = static_cast<int>(i);
    }
  }
  void on(const itch::StockTradingAction& m) { next(); tb.trading_state(m.stock_locate(), m.trading_state()); }
  void on(const itch::OperationalHalt& m) {
    next();
    tb.operational_halt(m.stock_locate(), m.market_code(), m.halt_action());
  }
  void on(const itch::AddOrder& m) { next(); tb.add(m.stock_locate(), m.order_ref(), m.side(), m.shares(), m.price()); }
  void on(const itch::AddOrderMpid& m) {
    next();
    tb.add(m.stock_locate(), m.order_ref(), m.side(), m.shares(), m.price());
  }
  void on(const itch::OrderExecuted& m) {
    const auto s = next();
    tb.execute(s, m.timestamp(), m.stock_locate(), m.order_ref(), m.executed_shares(), m.match_number(), 'E', '-', 0);
  }
  void on(const itch::OrderExecutedWithPrice& m) {
    const auto s = next();
    tb.execute(s, m.timestamp(), m.stock_locate(), m.order_ref(), m.executed_shares(), m.match_number(), 'C',
               m.printable(), m.execution_price());
  }
  void on(const itch::OrderCancel& m) { next(); tb.cancel(m.stock_locate(), m.order_ref(), m.cancelled_shares()); }
  void on(const itch::OrderDelete& m) { next(); tb.remove(m.stock_locate(), m.order_ref()); }
  void on(const itch::OrderReplace& m) {
    next();
    tb.replace(m.stock_locate(), m.original_order_ref(), m.new_order_ref(), m.shares(), m.price());
  }
  void on(const itch::Trade& m) {
    const auto s = next();
    tb.hidden(s, m.timestamp(), m.stock_locate(), m.order_ref(), m.side(), m.shares(), m.price(), m.match_number());
  }
  void on(const itch::CrossTrade& m) {
    const auto s = next();
    tb.cross(s, m.timestamp(), m.stock_locate(), m.shares(), m.cross_price(), m.match_number(), m.cross_type());
  }
  void on(const itch::BrokenTrade& m) {
    const auto s = next();
    tb.broken(s, m.timestamp(), m.stock_locate(), m.match_number());
  }
  template <class M>
  void on(const M&) { next(); }
};

static void write_rows(std::ofstream& f, const Rows& r) {
  const std::uint64_t n = r.ts.size();
  f.write(reinterpret_cast<const char*>(&n), 8);
  f.write(reinterpret_cast<const char*>(r.ts.data()), static_cast<std::streamsize>(n * 8));
  f.write(reinterpret_cast<const char*>(r.val.data()), static_cast<std::streamsize>(n * 8));
}

// usage: bridge MODE RAW MIDNIGHT OUT [SYMBOL...]   MODE is book or live
int main(int argc, char** argv) {
  if (argc < 5) return 2;
  const std::string mode = argv[1], raw = argv[2], out = argv[4];
  std::vector<std::string> wanted;
  for (int i = 5; i < argc; ++i) wanted.emplace_back(argv[i]);

  auto st = std::make_unique<State>();
  st->live = mode == "live";
  st->midnight = std::stoll(argv[3]);
  for (const auto& w : wanted) st->cap.push_back(Captured{w, {}, {}, {}, {}});

  const auto t0 = std::chrono::steady_clock::now();
  auto bk = std::make_unique<book::FastBook>();
  auto h = std::make_unique<Handler>(*bk, st.get(), &wanted);
  auto src = io::open_source(raw);
  const auto stats = itch::parse_stream(*src, *h, itch::StreamLimits{});
  st->finish_day();
  const double secs = std::chrono::duration<double>(std::chrono::steady_clock::now() - t0).count();

  std::printf("mode=%s messages=%llu clean=%d records=%llu used=%llu engines=%llu mid_rows=%llu flow_rows=%llu "
              "out_rows=%llu backwards=%llu seconds=%.3f\n",
              mode.c_str(), static_cast<unsigned long long>(stats.messages), stats.clean() ? 1 : 0,
              static_cast<unsigned long long>(st->records), static_cast<unsigned long long>(st->used),
              static_cast<unsigned long long>(st->engines), static_cast<unsigned long long>(st->mid_rows),
              static_cast<unsigned long long>(st->flow_rows), static_cast<unsigned long long>(st->out_rows),
              static_cast<unsigned long long>(st->backwards), secs);

  std::ofstream f(out, std::ios::binary);
  const std::uint64_t n = st->cap.size();
  f.write(reinterpret_cast<const char*>(&n), 8);
  for (const auto& c : st->cap) {
    const std::uint64_t len = c.symbol.size();
    f.write(reinterpret_cast<const char*>(&len), 8);
    f.write(c.symbol.data(), static_cast<std::streamsize>(len));
    write_rows(f, c.mid);
    write_rows(f, c.flow);
    write_rows(f, c.momentum);
    write_rows(f, c.imbalance);
  }
  return stats.clean() && st->backwards == 0 ? 0 : 1;
}
'''


def raw_path(day):
    """The day's raw ITCH file, under either of the names NASDAQ uses."""
    year, month, dd = day.split("-")
    for name in ("%s%s%s.NASDAQ_ITCH50.gz" % (month, dd, year), "S%s%s%s-v50.txt.gz" % (month, dd, year[2:])):
        path = os.path.join(RAW_DIR, name)
        if os.path.exists(path):
            return path
    return os.path.join(RAW_DIR, "%s%s%s.NASDAQ_ITCH50.gz" % (month, dd, year))


def series_of(frame):
    stamps = pd.DatetimeIndex(frame["ts"]).as_unit("ns").asi8
    return stamps, frame["value"].to_numpy(dtype="float64")


def exports(day):
    """Every exported stream for a day: {symbol: {"mid": (ts, values), "flow": ...}}.
    A symbol exported twice (alone and in the panel) must be the same both times."""
    found = {}

    def add(symbol, name, stamps, values, where):
        have = found.setdefault(symbol, {})
        if name in have:
            old_ts, old_val = have[name]
            if not (np.array_equal(old_ts, stamps) and same_bits(old_val, values)):
                raise SystemExit("%s %s %s: two exports disagree (%s)" % (day, symbol, name, where))
        have[name] = (stamps, values)

    for path in sorted(glob.glob(os.path.join(DATA_DIR, "*_%s.mid.parquet" % day))):
        symbol = os.path.basename(path)[: -len("_%s.mid.parquet" % day)]
        for name in ("mid", "flow"):
            frame = pd.read_parquet(os.path.join(DATA_DIR, "%s_%s.%s.parquet" % (symbol, day, name)))
            add(symbol, name, *series_of(frame), "single-stock export")
    folder = os.path.join(PANELS_DIR, day)
    if os.path.exists(os.path.join(folder, "panel.json")):
        with open(os.path.join(folder, "panel.json"), encoding="utf-8") as f:
            description = json.load(f)
        for name in ("mid", "flow"):
            frame = pd.read_parquet(os.path.join(folder, "%s.parquet" % name))
            for symbol, rows in frame.groupby("symbol", sort=True):
                add(symbol, name, *series_of(rows), "panel")
            for stock in description["stocks"]:
                found.setdefault(stock["symbol"], {}).setdefault(name, (np.array([], "<i8"), np.array([])))
        index = pd.read_parquet(os.path.join(folder, "index.parquet"))
        add(description["index"]["symbol"], "mid", *series_of(index), "panel index")
    return found


def days_available():
    days = set()
    for path in glob.glob(os.path.join(DATA_DIR, "*_*.mid.parquet")):
        found = re.search(r"_(\d{4}-\d{2}-\d{2})\.mid\.parquet$", path)
        if found:
            days.add(found.group(1))
    for path in glob.glob(os.path.join(PANELS_DIR, "*", "panel.json")):
        days.add(os.path.basename(os.path.dirname(path)))
    return sorted(day for day in days if os.path.exists(raw_path(day)))


def build(cxx, itchbook_dir, tmp):
    with open(os.path.join(tmp, "pipeline_fill.hpp"), "w", encoding="utf-8") as f:
        f.write(hitherto.compile_file(PROGRAM, backend="cpp").python)
    with open(os.path.join(tmp, "bridge.cpp"), "w", encoding="utf-8") as f:
        f.write(BRIDGE_CPP.lstrip())
    exe = os.path.join(tmp, "itch_day_live")
    subprocess.run(
        [cxx, "-std=c++20", "-O3", "-ffp-contract=off", "-DNDEBUG",
         "-I", os.path.join(ROOT, "runtime"), "-I", os.path.join(itchbook_dir, "include"), "-I", tmp,
         os.path.join(tmp, "bridge.cpp"),
         os.path.join(itchbook_dir, "src", "fast_book.cpp"),
         os.path.join(itchbook_dir, "src", "source.cpp"),
         "-lz", "-o", exe],
        check=True,
    )
    return exe


def run(exe, mode, raw, midnight, out, symbols):
    done = subprocess.run([exe, mode, raw, str(midnight), out] + symbols, capture_output=True, text=True)
    sys.stderr.write(done.stderr)
    line = done.stdout.strip().splitlines()[-1] if done.stdout.strip() else ""
    stats = dict(part.split("=", 1) for part in line.split())
    if done.returncode != 0:
        raise SystemExit("the C++ program failed (%d): %s" % (done.returncode, line))
    return stats


def read_rows(f):
    (n,) = struct.unpack("<Q", f.read(8))
    ts = np.frombuffer(f.read(n * 8), dtype="<i8").copy()
    val = np.frombuffer(f.read(n * 8), dtype="<f8").copy()
    return ts, val


def read_captured(path):
    captured = {}
    with open(path, "rb") as f:
        (n,) = struct.unpack("<Q", f.read(8))
        for _ in range(n):
            (length,) = struct.unpack("<Q", f.read(8))
            symbol = f.read(length).decode()
            captured[symbol] = {name: read_rows(f) for name in ("mid", "flow") + FEATURES}
    return captured


def same_bits(a, b):
    """Equal to the bit, any NaN matching any NaN."""
    a_nan, b_nan = np.isnan(a), np.isnan(b)
    if not np.array_equal(a_nan, b_nan):
        return False
    return np.array_equal(a[~a_nan].view(np.uint64), b[~b_nan].view(np.uint64))


def check_symbol(want_inputs, got, program):
    """Returns (failures, mid rows, flow rows, feature rows checked). Features
    are checked only for a symbol whose mid and flow were both exported."""
    failures = []
    inputs = {}
    for name in ("mid", "flow"):
        if name not in want_inputs:
            continue
        want_ts, want_val = want_inputs[name]
        got_ts, got_val = got[name]
        if not np.array_equal(want_ts, got_ts):
            failures.append("%s: %d exported rows, %d from the ITCH file, timestamps differ" % (name, len(want_ts), len(got_ts)))
        elif not same_bits(want_val, got_val):
            failures.append("%s: values differ from the export" % name)
        inputs[name] = pd.Series(want_val, index=pd.DatetimeIndex(want_ts.astype("datetime64[ns]")).tz_localize("UTC"))
    if failures or len(inputs) < 2 or not len(inputs["mid"]):
        return failures, len(got["mid"][0]), len(got["flow"][0]), 0
    features = program.run(**inputs)["features"]
    rows = 0
    for name in FEATURES:
        want = features[name]
        want_ts = want.index.as_unit("ns").asi8
        want_val = want.to_numpy(dtype="float64")
        got_ts, got_val = got[name]
        rows += len(got_ts)
        if not np.array_equal(want_ts, got_ts):
            failures.append("%s: pandas has %d rows, the live engine %d, timestamps differ" % (name, len(want_ts), len(got_ts)))
        elif not same_bits(want_val, got_val):
            both = ~np.isnan(want_val) & ~np.isnan(got_val)
            worst = float(np.max(np.abs(want_val[both] - got_val[both]))) if both.any() else float("nan")
            failures.append("%s: values differ from pandas (largest difference %.3g)" % (name, worst))
    return failures, len(got["mid"][0]), len(got["flow"][0]), rows


def check_day(exe, day, program, tmp, timing=True):
    raw = raw_path(day)
    wanted = exports(day)
    if not os.path.exists(raw) or not wanted:
        print("%s: needs %s and an export in demo/data/ (export_itch.py or export_panel.py)" % (day, raw))
        return 2
    symbols = sorted(wanted)
    midnight = pd.Timestamp(day, tz="America/New_York").value
    out = os.path.join(tmp, "captured_%s.bin" % day)

    book = run(exe, "book", raw, midnight, out, []) if timing else None
    live = run(exe, "live", raw, midnight, out, symbols)
    if live["clean"] != "1" or (book and book["clean"] != "1"):
        raise SystemExit("%s: the ITCH stream was not clean" % day)
    messages = int(live["messages"])
    live_s = float(live["seconds"])
    print("%s: %s messages, %s symbols with a live engine, %s mid and %s flow rows pushed, %s feature rows"
          % (day, f"{messages:,}", f"{int(live['engines']):,}", f"{int(live['mid_rows']):,}",
             f"{int(live['flow_rows']):,}", f"{int(live['out_rows']):,}"))
    if book:
        book_s = float(book["seconds"])
        print("  parser, book and tape builder alone: %.2f s (%.1f ns per message)" % (book_s, book_s * 1e9 / messages))
    print("  with the export rules and every engine: %.2f s (%.1f ns per message)" % (live_s, live_s * 1e9 / messages))

    captured = read_captured(out)
    bad = 0
    totals = [0, 0, 0, 0]
    for symbol in symbols:
        failures, mids, flows, rows = check_symbol(wanted[symbol], captured[symbol], program)
        if failures:
            bad += 1
            for failure in failures:
                print("  FAIL %s: %s" % (symbol, failure))
        else:
            totals[0] += 1
            totals[1] += mids if "mid" in wanted[symbol] else 0
            totals[2] += flows if "flow" in wanted[symbol] else 0
            totals[3] += rows
    print("  %d of %d exported symbols identical: %s mid and %s flow rows as exported, %s feature rows as pandas gives"
          % (totals[0], len(symbols), f"{totals[1]:,}", f"{totals[2]:,}", f"{totals[3]:,}"))
    return 1 if bad else 0


def main():
    parser = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    parser.add_argument("--day", action="append", help="YYYY-MM-DD; repeat for several (default: every day available)")
    parser.add_argument("--itchbook-dir", default=DEFAULT_ITCHBOOK)
    parser.add_argument("--no-timing", action="store_true", help="skip the pass with the parser and book alone")
    args = parser.parse_args()

    days = args.day or days_available()
    if not days:
        print("no day has both a raw ITCH file in %s and an export in demo/data/" % RAW_DIR)
        return 2
    if not os.path.exists(os.path.join(args.itchbook_dir, "src", "fast_book.cpp")):
        print("itchbook not found at %s (pass --itchbook-dir)" % args.itchbook_dir)
        return 2
    cxx = os.environ.get("CXX") or shutil.which("clang++") or shutil.which("g++")
    if not cxx:
        print("no C++20 compiler found")
        return 2

    program = hitherto.compile_file(PROGRAM, backend="pandas")
    rc = 0
    with tempfile.TemporaryDirectory(prefix="hto-itch-day-") as tmp:
        exe = build(cxx, args.itchbook_dir, tmp)
        for day in days:
            rc = max(rc, check_day(exe, day, program, tmp, timing=not args.no_timing))
    print("every exported symbol matched, from the raw ITCH file" if rc == 0 else "FAILED")
    return rc


if __name__ == "__main__":
    sys.exit(main())
