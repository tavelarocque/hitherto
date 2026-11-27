#!/usr/bin/env python3
"""Export many stocks' day from an itchbook tape, as the inputs of
examples/many_stocks.hto.

One stock at a time is scripts/export_itch.py. This script uses its
reading of the tape and its rules for `mid` and `flow` unchanged, for
many stocks at once, and writes two panels and one stream:

    mid     the mid-quote of each chosen stock, as export_itch.py defines it
    flow    the signed shares traded of each chosen stock, likewise
    index   the mid-quote of one exchange-traded fund, QQQ unless told otherwise

Which stocks. The rule is fixed here, before any result is looked at:

  1. Take every common stock listed on NASDAQ: market category Q, G or S
     in the day's stock directory, issue classification C, and not an
     exchange-traded product.
  2. Keep those with at least one execution against a displayed order
     that counts towards `flow`: regular session, not flagged, trading
     state T, printable.
  3. Sort them by the number of such executions, fewest first, and by
     symbol where the numbers are equal.
  4. Take 200 at evenly spaced places in that order, the first and the
     last included: place k * (N - 1) / 199 for k from 0 to 199, to the
     nearest whole number.

So the 200 run from the least traded stock of the day to the most
traded, and half of them trade less than the median stock. They are
not the 200 biggest. On 30 January 2020 step 2 leaves 2,301 stocks.
docs/13-thin-stocks.md counted 2,302: it did not ask for an execution
to be printable, and one stock that day, SSPK, had only executions
that were not. The median is the same either way, 387 executions.

The choice in step 2 reads the whole day: a stock is only a candidate
if it trades at some point. That is a universe built with hindsight,
of exactly the kind the language refuses in a feature. It is made here
in the open, and docs/20 says what follows from it.

The output goes to demo/data/panels/DATE/, which git ignores: exchange
data does not belong in the repository. The folder is one level down
from the single-stock files so that the scripts which list those do not
take it for one.

Needs numpy, pandas and pyarrow. Usage, from the repo root:
    python3 scripts/export_panel.py
    python3 scripts/export_panel.py --tape PATH/01302020.tape.gz --stocks 200 --index QQQ

Tapes are looked for in ~/CODE/itch-data/tape unless HITHERTO_ITCH_TAPES
names another folder.
"""

import argparse
import json
import os
import sys

HERE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.dirname(HERE)
sys.path.insert(0, HERE)
import export_itch  # noqa: E402

DEFAULT_TAPE = os.path.join(export_itch.TAPES, "01302020.tape.gz")
DEFAULT_OUT = os.path.join(ROOT, "demo", "data", "panels")
NASDAQ_LISTED = ("Q", "G", "S")  # Global Select, Global and Capital Market


def listed_common(symbols_path):
    """{locate: symbol} for every NASDAQ-listed common stock in the day's directory."""
    found = {}
    with open(symbols_path, encoding="utf-8") as f:
        next(f)  # the header line
        for line in f:
            locate, symbol, market, issue, etp = line.rstrip("\n").split("\t")[:5]
            if market in NASDAQ_LISTED and issue == "C" and etp == "N":
                found[int(locate)] = symbol
    return found


def executions(records):
    """For every locate, the number of records that count towards `flow`,
    as an array indexed by locate. The conditions are those of
    export_itch.streams, written once more for all locates together."""
    import numpy as np

    counted = (
        (records["phase"] == export_itch.REGULAR)
        & ((records["flags"] & export_itch.BAD_FLAGS) == 0)
        & (records["tstate"] == b"T")
        & np.isin(records["type"], [b"E", b"C"])
        & (records["sign"] != 0)
        & (records["printable"] != b"N")
    )
    return np.bincount(records["locate"][counted].astype(np.int64), minlength=65536)


def choose(candidates, how_many):
    """`how_many` of the candidates at evenly spaced places. `candidates` is
    a list of (executions, symbol, locate), and the result is a list of
    (place, executions, symbol, locate) in order of place."""
    ordered = sorted(candidates)
    n = len(ordered)
    if how_many >= n:
        return [(place,) + row for place, row in enumerate(ordered)]
    if how_many == 1:
        places = [(n - 1) // 2]
    else:
        # k * (n - 1) / (how_many - 1), to the nearest whole number, a half going up.
        places = sorted({(2 * k * (n - 1) + (how_many - 1)) // (2 * (how_many - 1)) for k in range(how_many)})
    return [(place,) + ordered[place] for place in places]


def output_paths(out_dir, date):
    folder = os.path.join(out_dir, date)
    return (
        os.path.join(folder, "mid.parquet"),
        os.path.join(folder, "flow.parquet"),
        os.path.join(folder, "index.parquet"),
        os.path.join(folder, "panel.json"),
    )


def export(tape_path, how_many, index_symbol, out_dir):
    """Write the three Parquet files and a JSON description. Returns the description."""
    try:
        import numpy as np
        import pandas as pd
        import pyarrow  # noqa: F401
    except ImportError as missing:
        raise SystemExit("this script needs numpy, pandas and pyarrow: %s" % missing)

    symbols_path = tape_path[: -len(".tape.gz")] + ".symbols.tsv"
    date = export_itch.tape_date(tape_path)
    midnight_utc_ns = pd.Timestamp(date, tz="America/New_York").value
    records = export_itch.read_tape(tape_path)

    listed = listed_common(symbols_path)
    counts = executions(records)
    candidates = [(int(counts[locate]), symbol, locate) for locate, symbol in listed.items() if counts[locate] > 0]
    chosen = choose(candidates, how_many)

    frames = {"mid": [], "flow": []}
    stocks = []
    for place, count, symbol, locate in chosen:
        mid, flow, detail = export_itch.streams(records, locate, midnight_utc_ns)
        if detail["flow records"] != count:
            raise SystemExit(
                "%s: counted %d executions for the choice and %d for the export" % (symbol, count, detail["flow records"])
            )
        for name, (stamps, values) in (("mid", mid), ("flow", flow)):
            frames[name].append(
                pd.DataFrame({"symbol": symbol, "ts": pd.to_datetime(stamps, unit="ns", utc=True), "value": values})
            )
        stocks.append({
            "symbol": symbol, "locate": locate, "place": place, "executions": count,
            "mid rows": detail["mid rows"], "flow rows": detail["flow rows"],
        })

    index_locate = export_itch.locate_of(symbols_path, index_symbol)
    (index_t, index_v), _, index_detail = export_itch.streams(records, index_locate, midnight_utc_ns)
    if not len(index_t):
        raise SystemExit("no usable records for the index %s" % index_symbol)

    mid_path, flow_path, index_path, json_path = output_paths(out_dir, date)
    os.makedirs(os.path.dirname(mid_path), exist_ok=True)
    for name, path in (("mid", mid_path), ("flow", flow_path)):
        pd.concat(frames[name], ignore_index=True).to_parquet(path, index=False)
    pd.DataFrame({"ts": pd.to_datetime(index_t, unit="ns", utc=True), "value": index_v}).to_parquet(
        index_path, index=False
    )
    ordered = sorted(count for count, _, _ in candidates)
    description = {
        "date": date,
        "tape": os.path.basename(tape_path),
        "rule": "NASDAQ-listed common stocks with at least one execution against a displayed order, "
                "sorted by the number of such executions and then by symbol, taken at evenly spaced places",
        "candidates": len(candidates),
        "listed common stocks": len(listed),
        "median executions among candidates": ordered[(len(ordered) - 1) // 2],
        "timestamps": "UTC; the tape counts nanoseconds from midnight US Eastern",
        "mid": "per stock, as scripts/export_itch.py: mid-quote in dollars just before each execution message",
        "flow": "per stock, as scripts/export_itch.py: signed shares against displayed orders, summed at each timestamp",
        "index": {"symbol": index_symbol, "locate": index_locate, "mid rows": index_detail["mid rows"]},
        "stocks": stocks,
    }
    with open(json_path, "w", encoding="utf-8") as f:
        json.dump(description, f, indent=1)
        f.write("\n")
    return description, (mid_path, flow_path, index_path, json_path)


def main():
    parser = argparse.ArgumentParser(description="Export many stocks' day from an itchbook tape.")
    parser.add_argument("--tape", default=DEFAULT_TAPE)
    parser.add_argument("--stocks", type=int, default=200)
    parser.add_argument("--index", default="QQQ")
    parser.add_argument("--out", default=DEFAULT_OUT)
    args = parser.parse_args()
    if not os.path.exists(args.tape):
        print("tape not found: %s" % args.tape)
        print("pass --tape, or set HITHERTO_ITCH_TAPES to the folder that holds the tapes")
        return 2
    if args.stocks < 1:
        print("--stocks must be at least 1")
        return 2
    description, paths = export(args.tape, args.stocks, args.index, args.out)
    stocks = description["stocks"]
    print("%d NASDAQ-listed common stocks, %d of them with an execution against a displayed order"
          % (description["listed common stocks"], description["candidates"]))
    print("%d chosen, from %s with %d executions to %s with %d; the median candidate has %d"
          % (len(stocks), stocks[0]["symbol"], stocks[0]["executions"], stocks[-1]["symbol"],
             stocks[-1]["executions"], description["median executions among candidates"]))
    print("%d mid rows and %d flow rows in all; index %s has %d mid rows"
          % (sum(s["mid rows"] for s in stocks), sum(s["flow rows"] for s in stocks),
             description["index"]["symbol"], description["index"]["mid rows"]))
    for path in paths:
        print("wrote %s" % os.path.relpath(path, ROOT))
    return 0


if __name__ == "__main__":
    sys.exit(main())
