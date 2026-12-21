#!/usr/bin/env python3
"""Check a latency-aligned copy of a LeRobot v3 dataset against its source, read only.

    python3 scripts/audit_aligned.py SOURCE ALIGNED
        [--latency observation.images.front=40ms --latency observation.state=0.002]

ALIGNED is a copy that pairs each action with observations recorded
earlier, as an aligner writes it (videos copied, each episode's last frames
dropped, the bookkeeping renumbered). The script finds how far each column
of the copy was moved against SOURCE, says for each input how many frames
older than the action it now is against the whole frames its --latency
needs (a bare number is seconds; an input not given is taken as on time),
and checks the copy's metadata and stats against its rows
(hitherto.robot.audit_aligned). Nothing is written.

Exit status: 0 when every input covers its latency and the copy is
consistent, 1 when not, 2 when a folder cannot be read.
"""

import argparse
import os
import sys

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT)

from hitherto import robot  # noqa: E402


def main(argv=None):
    ap = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    ap.add_argument("source", help="the dataset the copy was made from")
    ap.add_argument("aligned", help="the aligned copy")
    ap.add_argument("--latency", action="append", default=[], metavar="KEY=DURATION",
                    help="how late an input arrives, such as observation.images.front=40ms (a bare "
                         "number is seconds); repeat for each input")
    args = ap.parse_args(argv)
    latency = {}
    for item in args.latency:
        key, sep, value = item.partition("=")
        if not sep or not key or not value:
            ap.error("--latency takes KEY=DURATION, not %r" % item)
        try:
            latency[key] = float(value)
        except ValueError:
            latency[key] = value
    try:
        report = robot.audit_aligned(args.source, args.aligned, latency=latency or None)
    except (OSError, ValueError, KeyError, TypeError) as problem:
        print("cannot audit %s against %s: %s" % (args.aligned, args.source, problem))
        return 2
    sys.stdout.write(report.text())
    return 0 if report.ok else 1


if __name__ == "__main__":
    sys.exit(main())
