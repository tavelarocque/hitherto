#!/usr/bin/env python3
"""The latency to declare for an input, from logs of how old its data was.

    python3 scripts/frame_log_latency.py LOG.csv [LOG.csv ...] --column pose_age_ms
        [--unit ms] [--quantile 0.95 --quantile 0.99] [--fps 10]

Each LOG is a CSV with one row per frame and a column holding the age of
the input's data when the frame used it. An empty cell means nothing was
measured for that frame. A negative age means the two clocks that stamped
it disagree; those rows are left out and counted per file, since no
latency can be read from them. For each quantile this prints the latency
to declare (hitherto.robot.latency_from_ages), how many frames arrive
later than it, and with --fps how many whole frames back the input is
then read and how many frames are still read before they arrived. Nothing
is written.
"""

import argparse
import csv
import os
import sys

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT)

from hitherto import robot  # noqa: E402

UNITS = {"s": 1.0, "ms": 1e-3, "us": 1e-6}


def read_ages(paths, column, unit):
    """(ages in seconds, rows read, {path: negative ages left out})."""
    scale = UNITS[unit]
    ages, rows, negative = [], 0, {}
    for path in paths:
        with open(path, newline="") as f:
            reader = csv.DictReader(f)
            if column not in (reader.fieldnames or []):
                raise ValueError("%s has no column %r (columns: %s)"
                                 % (path, column, ", ".join(reader.fieldnames or [])))
            for row in reader:
                rows += 1
                cell = (row.get(column) or "").strip()
                if not cell:
                    continue
                age = float(cell) * scale
                if age < 0:
                    negative[path] = negative.get(path, 0) + 1
                    continue
                ages.append(age)
    return ages, rows, negative


def main(argv=None):
    ap = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    ap.add_argument("logs", nargs="+", metavar="LOG", help="a CSV with one row per frame")
    ap.add_argument("--column", required=True, help="the column holding the age of the input's data")
    ap.add_argument("--unit", choices=sorted(UNITS), default="ms", help="the unit of that column (default ms)")
    ap.add_argument("--quantile", type=float, action="append", default=[], metavar="Q",
                    help="share of frames the latency must cover; repeat for several (default 0.5, 0.95, 0.99)")
    ap.add_argument("--fps", type=float, default=None, help="with it, print the whole frames back at this rate and the frames still read too early")
    args = ap.parse_args(argv)
    try:
        ages, rows, negative = read_ages(args.logs, args.column, args.unit)
    except ValueError as problem:
        ap.error(str(problem))
    print("%s: %d rows in %d file%s, %d with an age" % (args.column, rows, len(args.logs),
                                                       "" if len(args.logs) == 1 else "s", len(ages)))
    for path, n in sorted(negative.items()):
        print("  left out %d negative age%s in %s (its clocks disagree)" % (n, "" if n == 1 else "s", path))
    if not ages:
        print("no ages to read a latency from")
        return 1
    for q in args.quantile or [0.5, 0.95, 0.99]:
        report = robot.latency_from_ages(ages, q)
        line = "q %-6g %s" % (q, report.text().rstrip("\n"))
        if args.fps:
            n = report.frames(args.fps)
            line += "; %d frame%s back at %g fps, %d read before they arrived" \
                    % (n, "" if n == 1 else "s", args.fps, report.early_at(args.fps))
        print(line)
    return 0


if __name__ == "__main__":
    sys.exit(main())
