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
sys.path.insert(0, HERE)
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



# ---- an invented day ---------------------------------------------------------
#
# The real days never meet three of the export rules on an exported symbol
# (a locked or crossed quote, a state other than T, a flagged record). An
# invented day in raw ITCH 5.0 meets every rule several times. It goes two
# ways: through itchbook's own itch-trades to a tape and export_itch.streams,
# as the real exports did, and through the C++ program above. The two must
# give the same rows, and the features must be what pandas gives.

INVENTED_DAY = "2019-11-04"
INVENTED_SYMBOLS = ("AAA", "BBB", "CCC")
TICK = 100  # one cent in ITCH price units


class ItchWriter:
    """ITCH 5.0 messages, each with its two-byte length, in time order."""

    def __init__(self):
        self.events = []  # (ts, order of writing, bytes)
        self.ref = 0
        self.match = 0

    def next_ref(self):
        self.ref += 1
        return self.ref

    def next_match(self):
        self.match += 1
        return self.match

    def put(self, ts, kind, locate, body):
        msg = kind.encode() + struct.pack(">HH", locate, 0) + int(ts).to_bytes(6, "big") + body
        self.events.append((int(ts), len(self.events), struct.pack(">H", len(msg)) + msg))

    def system(self, ts, code):
        self.put(ts, "S", 0, code.encode())

    def directory(self, ts, locate, stock):
        # market category, financial status, round lot, round lots only, issue
        # classification and subtype, authenticity, short sale, IPO, LULD tier,
        # ETP flag, ETP leverage, inverse: 39 bytes in all.
        self.put(ts, "R", locate, stock.ljust(8).encode() + b"QN" + struct.pack(">I", 100) + b"NCZ P N1N"
                 + struct.pack(">I", 0) + b"N")

    def trading(self, ts, locate, stock, state):
        self.put(ts, "H", locate, stock.ljust(8).encode() + state.encode() + b" " + b"    ")

    def halt(self, ts, locate, stock, market, action):
        self.put(ts, "h", locate, stock.ljust(8).encode() + market.encode() + action.encode())

    def add(self, ts, locate, stock, side, shares, price):
        ref = self.next_ref()
        self.put(ts, "A", locate, struct.pack(">Q", ref) + side.encode() + struct.pack(">I", shares)
                 + stock.ljust(8).encode() + struct.pack(">I", price))
        return ref

    def execute(self, ts, locate, ref, shares):
        self.put(ts, "E", locate, struct.pack(">QIQ", ref, shares, self.next_match()))

    def execute_at(self, ts, locate, ref, shares, printable, price):
        self.put(ts, "C", locate, struct.pack(">QIQ", ref, shares, self.next_match()) + printable.encode()
                 + struct.pack(">I", price))

    def delete(self, ts, locate, ref):
        self.put(ts, "D", locate, struct.pack(">Q", ref))

    def hidden(self, ts, locate, stock, shares, price):
        self.put(ts, "P", locate, struct.pack(">Q", 0) + b"B" + struct.pack(">I", shares)
                 + stock.ljust(8).encode() + struct.pack(">IQ", price, self.next_match()))

    def cross(self, ts, locate, stock, shares, price, kind):
        self.put(ts, "Q", locate, struct.pack(">Q", shares) + stock.ljust(8).encode()
                 + struct.pack(">IQ", price, self.next_match()) + kind.encode())

    def broken(self, ts, locate, match):
        self.put(ts, "B", locate, struct.pack(">Q", match))

    def bytes(self):
        return b"".join(msg for _, _, msg in sorted(self.events))


class InventedStock:
    """One symbol's book as the writer sees it, so that every execution is
    against an order that rests (unless it is meant to be an orphan)."""

    def __init__(self, writer, locate, stock, rng, centre):
        self.w, self.locate, self.stock, self.rng = writer, locate, stock, rng
        self.centre = centre
        self.resting = {}  # ref -> [side, shares, price]

    def add(self, ts, side, shares, price):
        ref = self.w.add(ts, self.locate, self.stock, side, shares, price)
        self.resting[ref] = [side, shares, price]
        return ref

    def delete(self, ts, ref):
        self.w.delete(ts, self.locate, ref)
        del self.resting[ref]

    def best(self, side):
        refs = [r for r, o in self.resting.items() if o[0] == side]
        if not refs:
            return None
        key = (lambda r: self.resting[r][2]) if side == "S" else (lambda r: -self.resting[r][2])
        return min(refs, key=lambda r: (key(r), r))

    def fill(self, ts, ref, shares, kind="E", printable="Y"):
        if kind == "E":
            self.w.execute(ts, self.locate, ref, shares)
        else:
            self.w.execute_at(ts, self.locate, ref, shares, printable, self.resting[ref][2])
        self.resting[ref][1] -= shares
        if self.resting[ref][1] <= 0:
            del self.resting[ref]

    def tidy(self, ts):
        """Keep the book two-sided around the centre and never locked."""
        bid, ask = self.centre - TICK, self.centre + TICK
        for ref, (side, _, price) in list(self.resting.items()):
            if (side == "B" and price >= ask) or (side == "S" and price <= bid) or abs(price - self.centre) > 4 * TICK:
                self.delete(ts, ref)
        if self.best("B") is None:
            self.add(ts, "B", 300, bid)
        if self.best("S") is None:
            self.add(ts, "S", 300, ask)

    def step(self, ts):
        rng = self.rng
        self.centre += TICK * int(rng.integers(-1, 2))
        self.tidy(ts)
        offset = TICK * int(rng.integers(1, 3))
        self.add(ts, "B", 100 * int(rng.integers(1, 6)), self.centre - offset)
        self.add(ts, "S", 100 * int(rng.integers(1, 6)), self.centre + offset)
        side = "S" if rng.random() < 0.5 else "B"
        ref = self.best(side)
        roll = rng.random()
        whole = self.resting[ref][1]
        part = min(whole, 100 * int(rng.integers(1, 4)))
        if roll < 0.55:
            self.fill(ts, ref, part)
        elif roll < 0.70:
            self.fill(ts, ref, part, "C", "Y")
        elif roll < 0.75:
            self.fill(ts, ref, part, "C", "N")
        elif roll < 0.85:
            self.w.hidden(ts, self.locate, self.stock, 100, self.centre)
        else:
            # One order filling two resting ones at the same nanosecond: the
            # whole of the best and part of the next, so the two records see
            # different quotes.
            price = self.resting[ref][2] + (TICK if side == "S" else -TICK)
            nxt = self.add(ts, side, 200, price)
            self.fill(ts, ref, whole)
            self.fill(ts, nxt, 100)


def invented_itch(path):
    """Write the invented day to path (gzip) and return its symbols."""
    import gzip

    rng = np.random.default_rng(20191104)
    w = ItchWriter()
    s = lambda h, m=0, sec=0.0: int(((h * 60 + m) * 60 + sec) * 1e9)  # noqa: E731
    w.system(s(3, 5), "O")
    stocks = {}
    for locate, stock in enumerate(INVENTED_SYMBOLS, start=1):
        w.directory(s(3, 6), locate, stock)
        stocks[stock] = InventedStock(w, locate, stock, rng, 1000000 + 250000 * locate)
    w.trading(s(3, 7), 1, "AAA", "T")
    w.trading(s(3, 7), 2, "BBB", "T")  # CCC has no state until 9:45
    w.system(s(4), "S")

    # Before the open: executions that are outside the regular session.
    for stock in stocks.values():
        stock.tidy(s(9))
        for k in range(5):
            stock.step(s(9, 0, 10 * k))
    w.cross(s(9, 30), 1, "AAA", 5000, stocks["AAA"].centre, "O")
    w.system(s(9, 30), "Q")

    # The regular session, 9:30 to 10:30, every symbol stepping on its own
    # clock. AAA meets the rare rules when its clock passes 9:40.
    end = s(10, 30)
    for stock in stocks.values():
        ts, special = s(9, 30, 0.5), stock.stock == "AAA"
        while ts < end:
            if special and ts >= s(9, 40):
                rare_rules(w, stock, ts)
                special = False
                ts += 1000
            stock.step(ts)
            ts += int(rng.integers(50_000_000, 2_000_000_000))
    w.trading(s(9, 45), 3, "CCC", "T")  # CCC's executions before this have state '?'

    w.system(s(16), "M")
    for stock in stocks.values():
        for k in range(5):
            stock.step(s(16, 0, 1 + 10 * k))
    w.system(s(20), "E")
    w.system(s(20, 5), "C")
    with gzip.open(path, "wb") as f:
        f.write(w.bytes())
    return list(INVENTED_SYMBOLS)


def rare_rules(w, a, t):
    """At time t (nanoseconds), one symbol meets each rule that the real days
    never bring to an exported symbol, and a few that they do."""
    # A locked quote, then a crossed one, at an execution.
    a.tidy(t)
    locked = a.add(t, "B", 100, a.resting[a.best("S")][2])
    a.fill(t + 1, a.best("S"), 100)
    a.delete(t + 2, locked)
    a.tidy(t + 3)
    crossed = a.add(t + 3, "B", 100, a.resting[a.best("S")][2] + TICK)
    a.fill(t + 4, a.best("S"), 100)
    a.delete(t + 5, crossed)
    # One side empty: every ask taken off, then a bid executed.
    a.tidy(t + 6)
    for ref in [r for r, o in a.resting.items() if o[0] == "S"]:
        a.delete(t + 7, ref)
    a.fill(t + 8, a.best("B"), 100)
    a.tidy(t + 9)
    # An over-execution, and an execution against an order that never rested.
    over = a.add(t + 10, "S", 100, a.centre + TICK)
    w.execute(t + 11, 1, over, 300)
    del a.resting[over]
    w.execute(t + 12, 1, 10 ** 12, 100)
    # A NASDAQ operational halt, with an execution inside it.
    a.tidy(t + 13)
    w.halt(t + 13, 1, "AAA", "Q", "H")
    a.fill(t + 14, a.best("S"), 100)
    w.halt(t + 15, 1, "AAA", "Q", "T")
    # A trading halt (state H), with an execution inside it.
    a.tidy(t + 16)
    w.trading(t + 16, 1, "AAA", "H")
    a.fill(t + 17, a.best("B"), 100)
    w.trading(t + 18, 1, "AAA", "T")
    w.broken(t + 19, 1, 1)


def build_itch_trades(cxx, itchbook_dir, tmp):
    exe = os.path.join(tmp, "itch_trades")
    subprocess.run(
        [cxx, "-std=c++20", "-O2", "-DNDEBUG", "-I", os.path.join(itchbook_dir, "include"),
         os.path.join(itchbook_dir, "tools", "itch_trades.cpp"),
         os.path.join(itchbook_dir, "src", "fast_book.cpp"),
         os.path.join(itchbook_dir, "src", "reference_book.cpp"),
         os.path.join(itchbook_dir, "src", "source.cpp"),
         "-lz", "-o", exe],
        check=True,
    )
    return exe


def check_invented(exe, trades_exe, program, tmp):
    import export_itch

    day = INVENTED_DAY
    year, month, dd = day.split("-")
    raw = os.path.join(tmp, "invented.itch.gz")
    symbols = invented_itch(raw)
    prefix = os.path.join(tmp, "%s%s%s" % (month, dd, year))
    done = subprocess.run([trades_exe, "--out", prefix, raw], capture_output=True, text=True)
    if done.returncode != 0:
        raise SystemExit("itch-trades failed on the invented day: %s" % done.stderr.strip())
    midnight = pd.Timestamp(day, tz="America/New_York").value
    records = export_itch.read_tape(prefix + ".tape.gz")

    # Every rule has to bite, or the day tests less than it claims.
    regular = records[records["phase"] == 1]
    shown = {
        "outside the regular session": int(np.sum(records["phase"] != 1)),
        "orphan": int(np.sum((regular["flags"] & 16) != 0)),
        "over-executed": int(np.sum((regular["flags"] & 8) != 0)),
        "operational halt": int(np.sum((regular["flags"] & 32) != 0)),
        "state H": int(np.sum(regular["tstate"] == b"H")),
        "no state yet": int(np.sum(regular["tstate"] == b"?")),
    }
    wanted, totals = {}, {}
    for symbol in symbols:
        locate = export_itch.locate_of(prefix + ".symbols.tsv", symbol)
        mid, flow, counts = export_itch.streams(records, locate, midnight)
        wanted[symbol] = {"mid": mid, "flow": flow}
        for key, value in counts.items():
            totals[key] = totals.get(key, 0) + value
    usable = regular[((regular["flags"] & 56) == 0) & (regular["tstate"] == b"T")]
    quoted = usable[np.isin(usable["type"], [b"E", b"C", b"P"]) & (usable["bid_px"] > 0) & (usable["ask_px"] > 0)]
    shown["locked quote"] = int(np.sum(quoted["bid_px"] == quoted["ask_px"]))
    shown["crossed quote"] = int(np.sum(quoted["bid_px"] > quoted["ask_px"]))
    shown["one side of the book empty"] = totals["one side of the book empty"]
    shown["non-printable executions"] = totals["non-printable executions"]
    shown["hidden executions"] = int(np.sum(usable["type"] == b"P"))
    shown["records sharing a timestamp (mid)"] = totals["mid records"] - totals["mid rows"]
    shown["records sharing a timestamp (flow)"] = totals["flow records"] - totals["flow rows"]
    missing = [name for name, count in shown.items() if count == 0]
    if missing:
        print("FAIL the invented day does not meet: %s" % ", ".join(missing))
        return 1

    out = os.path.join(tmp, "captured_invented.bin")
    live = run(exe, "live", raw, midnight, out, symbols)
    if live["clean"] != "1":
        print("FAIL the invented ITCH stream was not clean")
        return 1
    captured = read_captured(out)
    bad, rows = 0, 0
    for symbol in symbols:
        failures, _, _, n = check_symbol(wanted[symbol], captured[symbol], program)
        rows += n
        for failure in failures:
            print("  FAIL invented %s: %s" % (symbol, failure))
        bad += bool(failures)
    print("invented day: %s messages, every rule met (%s); %d of %d symbols identical to the tape route, "
          "%s mid and %s flow rows, %s feature rows as pandas gives"
          % (f"{int(live['messages']):,}", ", ".join("%s %d" % kv for kv in shown.items()),
             len(symbols) - bad, len(symbols), f"{totals['mid rows']:,}", f"{totals['flow rows']:,}", f"{rows:,}"))
    return 1 if bad else 0


def main():
    parser = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    parser.add_argument("--day", action="append", help="YYYY-MM-DD; repeat for several (default: every day available)")
    parser.add_argument("--itchbook-dir", default=DEFAULT_ITCHBOOK)
    parser.add_argument("--no-timing", action="store_true", help="skip the pass with the parser and book alone")
    parser.add_argument("--invented-only", action="store_true", help="run the invented day and no real one")
    args = parser.parse_args()

    days = [] if args.invented_only else (args.day or days_available())
    if not days and not args.invented_only:
        print("no real day: none has both a raw ITCH file in %s and an export in demo/data/" % RAW_DIR)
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
        rc = check_invented(exe, build_itch_trades(cxx, args.itchbook_dir, tmp), program, tmp)
        for day in days:
            rc = max(rc, check_day(exe, day, program, tmp, timing=not args.no_timing))
    print(("the invented day and every exported symbol matched, from the raw ITCH file" if days else
           "the invented day matched") if rc == 0 else "FAILED")
    return rc


if __name__ == "__main__":
    sys.exit(main())
