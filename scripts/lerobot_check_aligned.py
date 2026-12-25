#!/usr/bin/env python3
"""Load a dataset and its latency-aligned copy with LeRobot itself and compare every sample.

    python3 scripts/lerobot_check_aligned.py SOURCE ALIGNED [--chunk 20]

hitherto.robot.audit_aligned says, from the files, which source frame each
column of the copy holds (aligned frame k of an episode holds source frame
k + shift). This checks the same thing through LeRobot's own loader: every
aligned sample is loaded with LeRobotDataset, and each traced column and
each camera's decoded image must equal the source sample at k + its shift,
bit for bit. Each input is also compared with the source at the action's
frame, to show the comparison can tell the two apart. With --chunk N it
then loads the first and last frame of every episode with an action chunk
of N frames and one frame of image history, as a chunked policy trains.

This needs LeRobot with its dataset extra and torch
(pip install 'lerobot[dataset]'), so CI does not run it; it was run on a
real dataset and its copy when docs/56 was written. Nothing is written.

Exit status: 0 when every sample matches, 1 when not.
"""

import argparse
import os
import sys
import time

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT)

from hitherto import robot  # noqa: E402


def main(argv=None):
    ap = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    ap.add_argument("source")
    ap.add_argument("aligned")
    ap.add_argument("--chunk", type=int, default=0, help="also load an action chunk of this many frames")
    args = ap.parse_args(argv)

    import torch
    from lerobot.datasets.lerobot_dataset import LeRobotDataset

    report = robot.audit_aligned(args.source, args.aligned)
    shifts = {k: s for k, s in report.shifts.items() if s is not None}
    action = shifts.get("action")
    src = LeRobotDataset(repo_id="local/source", root=args.source)
    dst = LeRobotDataset(repo_id="local/aligned", root=args.aligned)
    keys = [k for k in shifts if k in dst.meta.features]
    print("source %d frames, aligned %d frames over %d episodes; shifts %s"
          % (len(src), len(dst), dst.meta.total_episodes,
             ", ".join("%s %+d" % (k, shifts[k]) for k in sorted(keys))))

    equal = dict.fromkeys(keys, 0)
    differs_at_action = dict.fromkeys([k for k in keys if k.startswith("observation.")], 0)
    samples = 0
    t0 = time.time()
    for e in range(dst.meta.total_episodes):
        a0 = int(dst.meta.episodes[e]["dataset_from_index"])
        s0 = int(src.meta.episodes[e]["dataset_from_index"])
        cache = {}

        def source_item(i):
            if i not in cache:
                cache[i] = src[s0 + i]
            return cache[i]

        for k in range(int(dst.meta.episodes[e]["length"])):
            item = dst[a0 + k]
            samples += 1
            for key in keys:
                equal[key] += bool(torch.equal(item[key], source_item(k + shifts[key])[key]))
            if action is not None:
                for key in differs_at_action:
                    if shifts[key] != action:
                        differs_at_action[key] += not torch.equal(item[key], source_item(k + action)[key])
            for i in [i for i in cache if i < k - 8]:
                del cache[i]
    ok = samples == len(dst) and all(v == samples for v in equal.values())
    for key in sorted(keys):
        line = "  %-38s %d of %d samples equal the source at k%+d" % (key, equal[key], samples, shifts[key])
        if key in differs_at_action and shifts[key] != action:
            line += "; %d differ from it at the action's frame" % differs_at_action[key]
        print(line)
    print("compared in %.0f s" % (time.time() - t0))

    if args.chunk:
        fps = dst.meta.fps
        cams = list(dst.meta.camera_keys)
        dt = {"action": [i / fps for i in range(args.chunk)], **{c: [-1 / fps, 0.0] for c in cams}}
        chunked = LeRobotDataset(repo_id="local/aligned", root=args.aligned, delta_timestamps=dt)
        pads = loaded = 0
        for e in range(chunked.meta.total_episodes):
            a0, length = int(chunked.meta.episodes[e]["dataset_from_index"]), int(chunked.meta.episodes[e]["length"])
            for k in sorted({0, length - 1}):
                item = chunked[a0 + k]
                loaded += 1
                pads += int(item["action_is_pad"].sum())
                if tuple(item["action"].shape[:1]) != (args.chunk,) or any(item[c].shape[0] != 2 for c in cams):
                    print("  episode %d frame %d: wrong shapes" % (e, k))
                    ok = False
        print("  chunk of %d: %d first and last frames loaded, %d padded action steps" % (args.chunk, loaded, pads))
    print("ALL MATCH" if ok else "MISMATCH")
    return 0 if ok else 1


if __name__ == "__main__":
    sys.exit(main())
