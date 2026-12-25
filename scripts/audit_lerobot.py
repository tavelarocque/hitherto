#!/usr/bin/env python3
"""Audit the timing of LeRobot datasets, read only.

    python3 scripts/audit_lerobot.py DATASET [DATASET ...]
        [--latency observation.images.front=40ms --latency observation.state=2ms]
        [--chunk 20]

For each dataset folder (one with meta/info.json): its episodes, frames and
fps, which features are inputs and which are labels, whether its
timestamps carry real timing or only frame_index / fps, and frames that
are not one frame after the frame before them. With --latency and
--chunk, also checks the loader ACT would build for it (each input at the
current frame, CHUNK actions from it) against those latencies, and prints
the offsets that would be safe. Nothing in the dataset is written; with
--indices OUT, the positions of the samples to train on go to OUT. See
hitherto.robot.
"""

import argparse
import os
import sys

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT)

from hitherto import robot  # noqa: E402


def main(argv=None):
    ap = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    ap.add_argument("datasets", nargs="+", metavar="DATASET",
                    help="a LeRobot dataset folder, one with meta/info.json")
    ap.add_argument("--latency", action="append", default=[], metavar="KEY=DURATION",
                    help="how late an input arrives, such as observation.images.front=40ms; "
                         "repeat for each input. An input not given is taken as on time")
    ap.add_argument("--chunk", type=int, default=None, metavar="N",
                    help="the number of actions ACT predicts from each frame; "
                         "with it, the loader ACT would build is checked")
    ap.add_argument("--indices", metavar="OUT",
                    help="with --chunk and one dataset: write the positions of the samples to train on, "
                         "one per line, skipping the episode starts the loader would clamp onto a frame "
                         "that has not arrived (hitherto.robot.usable_indices)")
    args = ap.parse_args(argv)
    if args.latency and args.chunk is None:
        ap.error("--latency needs --chunk, the chunk size of the loader to check")
    if args.indices and (args.chunk is None or len(args.datasets) != 1):
        ap.error("--indices needs --chunk and exactly one dataset")
    latency = {}
    for item in args.latency:
        key, sep, value = item.partition("=")
        if not sep:
            ap.error("--latency takes KEY=DURATION, such as observation.images.front=40ms")
        latency[key] = value
    leaky = 0
    for path in args.datasets:
        if not os.path.exists(os.path.join(path, "meta", "info.json")):
            print("%s: not a LeRobot dataset (no meta/info.json)" % path)
            continue
        try:
            report = robot.audit_lerobot(path, latency=latency or None, chunk_size=args.chunk)
        except ValueError as problem:
            print("%s: %s" % (path, problem))
            continue
        sys.stdout.write(report.text())
        leaky += report.loader is not None and not report.loader.ok
        if args.indices:
            keep = robot.usable_indices(report.episode_lengths, report.first_usable_frame)
            with open(args.indices, "w") as f:
                f.write("".join("%d\n" % i for i in keep))
            print("wrote %d of %d sample positions to %s" % (len(keep), report.frames, args.indices))
    return 1 if leaky else 0


if __name__ == "__main__":
    sys.exit(main())
