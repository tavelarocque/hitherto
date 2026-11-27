#!/usr/bin/env python3
"""Export one symbol's day from an itchbook tape as two Hitherto inputs.

The tape is the per-execution file that itchbook's `itch-trades` writes
from a NASDAQ TotalView-ITCH 5.0 day: one 64-byte record per execution
message, with the displayed best bid and ask as they stood just before
that message. Its layout is in itchbook's include/itchbook/tape/record.hpp.

This script reads the tape and writes the two streams that
examples/pipeline.hto declares:

    mid    the mid-quote, in dollars, just before each execution message
    flow   signed shares traded: positive when the buyer was the aggressor

Rules, all of them choices worth knowing about:

  * Regular session only, between the open and close system events.
  * Records flagged as orphan, over-executed or under an operational
    halt are dropped, and so are records outside trading state `T`.
  * mid uses E, C and P records with both sides of the book present and
    the bid below the ask. It is (bid + ask) / 2.
  * flow uses E and C records, which hit displayed orders and so have a
    known aggressor. P records (hidden orders, no aggressor side) and C
    records marked non-printable are left out.
  * Several records often share one timestamp, to the nanosecond: one
    incoming order filling several resting ones. A Hitherto stream needs
    strictly increasing timestamps, so each timestamp keeps one row.
    For mid that is the last record at that time, in file order. For
    flow it is the sum of the signed shares at that time.

Timestamps in the tape are nanoseconds since midnight, US Eastern. They
are written as UTC.

The output goes to demo/data/, which git ignores: exchange data does not
belong in the repository.

Needs numpy, pandas and pyarrow. Usage, from the repo root:
    python3 scripts/export_itch.py
    python3 scripts/export_itch.py --tape PATH/01302020.tape.gz --symbol CROX

Tapes are looked for in ~/CODE/itch-data/tape unless HITHERTO_ITCH_TAPES
names another folder.
"""

import argparse
import functools
import gzip
import json
import os
import re
import sys

HERE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.dirname(HERE)

# The folder itchbook writes its tapes into. HITHERTO_ITCH_TAPES overrides it.
TAPES = os.environ.get("HITHERTO_ITCH_TAPES", os.path.expanduser("~/CODE/itch-data/tape"))
DEFAULT_TAPE = os.path.join(TAPES, "12302019.tape.gz")
DEFAULT_SYMBOL = "AAPL"
DEFAULT_OUT = os.path.join(ROOT, "demo", "data")

MAGIC = b"ITCHTAPE"
HEADER_BYTES = 24
RECORD_BYTES = 64
REGULAR = 1  # the session phase between the open and close system events
BAD_FLAGS = 8 | 16 | 32  # over-executed, orphan, operational halt
PRICE_UNITS = 10_000  # ITCH prices are whole numbers of 1/10,000 of a dollar


def record_dtype():
    import numpy as np

    return np.dtype(
        {
            "names": ["ts", "match", "ref", "seq", "shares", "price", "bid_px", "ask_px",
                      "bid_sz", "ask_sz", "locate", "type", "printable", "side", "sign",
                      "tstate", "phase", "at_head", "flags"],
            "formats": ["<u8", "<u8", "<u8", "<u4", "<u4", "<u4", "<u4", "<u4", "<u4", "<u4",
                        "<u2", "S1", "S1", "S1", "i1", "S1", "u1", "u1", "u1"],
            "offsets": [0, 8, 16, 24, 28, 32, 36, 40, 44, 48, 52, 54, 55, 56, 57, 58, 59, 60, 61],
            "itemsize": RECORD_BYTES,
        }
    )


@functools.lru_cache(maxsize=1)
def read_tape(path):
    """Every record of a tape, as a read-only numpy structured array in file
    order. The last tape read is kept, so several symbols of one day cost one read."""
    import numpy as np

    with gzip.open(path, "rb") as f:
        header = f.read(HEADER_BYTES)
        raw = f.read()
    if header[:8] != MAGIC:
        raise ValueError("%s is not an itchbook tape" % path)
    version = int.from_bytes(header[8:12], "little")
    size = int.from_bytes(header[12:16], "little")
    if version != 1 or size != RECORD_BYTES:
        raise ValueError("unsupported tape: version %d, record size %d" % (version, size))
    if len(raw) % RECORD_BYTES:
        raise ValueError("%s is truncated" % path)
    return np.frombuffer(raw, dtype=record_dtype())


def tape_date(path):
    """The trading day, from a tape named MMDDYYYY.tape.gz, as YYYY-MM-DD."""
    found = re.match(r"(\d{2})(\d{2})(\d{4})\.tape\.gz$", os.path.basename(path))
    if not found:
        raise ValueError("cannot read the date from the file name %s" % os.path.basename(path))
    month, day, year = found.groups()
    return "%s-%s-%s" % (year, month, day)


def locate_of(symbols_path, symbol):
    """The day's locate code for a symbol, from the tape's stock directory."""
    with open(symbols_path, encoding="utf-8") as f:
        next(f)  # the header line
        for line in f:
            fields = line.rstrip("\n").split("\t")
            if fields[1] == symbol:
                return int(fields[0])
    raise ValueError("%s is not in %s" % (symbol, symbols_path))


def streams(records, locate, midnight_utc_ns):
    """The two streams for one locate. Returns (mid, flow, counts), where a
    stream is a pair of numpy arrays: timestamps in UTC nanoseconds, values."""
    import numpy as np

    counts = {}
    mine = records[records["locate"] == locate]
    counts["records for the symbol"] = len(mine)
    regular = mine[mine["phase"] == REGULAR]
    counts["outside the regular session"] = len(mine) - len(regular)
    usable = regular[((regular["flags"] & BAD_FLAGS) == 0) & (regular["tstate"] == b"T")]
    counts["flagged or not in trading state"] = len(regular) - len(usable)
    if len(usable) > 1 and (np.diff(usable["ts"].astype(np.int64)) < 0).any():
        raise ValueError("the tape's timestamps go backwards for this symbol")

    # mid: the quote before each execution message, the last one at each timestamp.
    quoted = usable[np.isin(usable["type"], [b"E", b"C", b"P"])]
    two_sided = quoted[(quoted["bid_px"] > 0) & (quoted["ask_px"] > 0)]
    counts["one side of the book empty"] = len(quoted) - len(two_sided)
    sane = two_sided[two_sided["bid_px"] < two_sided["ask_px"]]
    counts["locked or crossed quote"] = len(two_sided) - len(sane)
    stamps = sane["ts"].astype(np.int64)
    last_at_stamp = np.append(stamps[1:] != stamps[:-1], True)
    mid_t = stamps[last_at_stamp] + midnight_utc_ns
    both = sane["bid_px"].astype(np.int64) + sane["ask_px"].astype(np.int64)
    mid_v = both[last_at_stamp] / (2.0 * PRICE_UNITS)
    counts["mid records"] = len(sane)
    counts["mid rows"] = len(mid_t)

    # flow: signed shares against displayed orders, summed at each timestamp.
    signed = usable[np.isin(usable["type"], [b"E", b"C"]) & (usable["sign"] != 0)]
    printable = signed[signed["printable"] != b"N"]
    counts["non-printable executions"] = len(signed) - len(printable)
    stamps = printable["ts"].astype(np.int64)
    amounts = printable["sign"].astype(np.int64) * printable["shares"].astype(np.int64)
    flow_t, start = np.unique(stamps, return_index=True)
    flow_v = np.add.reduceat(amounts, start).astype("float64") if len(stamps) else amounts.astype("float64")
    flow_t = flow_t + midnight_utc_ns
    counts["flow records"] = len(printable)
    counts["flow rows"] = len(flow_t)
    return (mid_t, mid_v), (flow_t, flow_v), counts


def output_paths(out_dir, symbol, date):
    stem = os.path.join(out_dir, "%s_%s" % (symbol, date))
    return stem + ".mid.parquet", stem + ".flow.parquet", stem + ".json"


def export(tape_path, symbol, out_dir):
    """Write the two Parquet files and a small JSON description. Returns the counts."""
    try:
        import numpy as np  # noqa: F401
        import pandas as pd
        import pyarrow  # noqa: F401
    except ImportError as missing:
        raise SystemExit("this script needs numpy, pandas and pyarrow: %s" % missing)

    symbols_path = tape_path[: -len(".tape.gz")] + ".symbols.tsv"
    date = tape_date(tape_path)
    locate = locate_of(symbols_path, symbol)
    midnight_utc_ns = pd.Timestamp(date, tz="America/New_York").value
    mid, flow, counts = streams(read_tape(tape_path), locate, midnight_utc_ns)
    if not len(mid[0]) or not len(flow[0]):
        raise SystemExit("no usable records for %s in %s" % (symbol, tape_path))

    os.makedirs(out_dir, exist_ok=True)
    mid_path, flow_path, json_path = output_paths(out_dir, symbol, date)
    for path, (stamps, values) in ((mid_path, mid), (flow_path, flow)):
        frame = pd.DataFrame({"ts": pd.to_datetime(stamps, unit="ns", utc=True), "value": values})
        frame.to_parquet(path, index=False)
    description = {
        "symbol": symbol,
        "date": date,
        "tape": os.path.basename(tape_path),
        "locate": locate,
        "timestamps": "UTC; the tape counts nanoseconds from midnight US Eastern",
        "mid": "mid-quote in dollars just before each execution message; last record at each timestamp",
        "flow": "signed shares against displayed orders, buyer-initiated positive; summed at each timestamp",
        "counts": counts,
    }
    with open(json_path, "w", encoding="utf-8") as f:
        json.dump(description, f, indent=2)
        f.write("\n")
    return counts, (mid_path, flow_path, json_path)


def main():
    parser = argparse.ArgumentParser(description="Export one symbol-day from an itchbook tape.")
    parser.add_argument("--tape", default=DEFAULT_TAPE)
    parser.add_argument("--symbol", default=DEFAULT_SYMBOL)
    parser.add_argument("--out", default=DEFAULT_OUT)
    args = parser.parse_args()
    if not os.path.exists(args.tape):
        print("tape not found: %s" % args.tape)
        print("pass --tape, or set HITHERTO_ITCH_TAPES to the folder that holds the tapes")
        return 2
    counts, paths = export(args.tape, args.symbol, args.out)
    for name, value in counts.items():
        print("%-34s %8d" % (name, value))
    for path in paths:
        print("wrote %s" % os.path.relpath(path, ROOT))
    return 0


if __name__ == "__main__":
    sys.exit(main())
