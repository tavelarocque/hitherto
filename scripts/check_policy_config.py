#!/usr/bin/env python3
"""Check a LeRobot policy's config against the latency of each input, read only.

    python3 scripts/check_policy_config.py CONFIG.json
        [--latency observation.images.front=40ms --latency observation.state=2ms]
        [--fps 10 | --dataset DATASET] [--feature KEY ...] [--type TYPE]
        [--rename DATASET_KEY=POLICY_KEY]

CONFIG.json is a policy's config, as LeRobot saves it next to a trained
policy (pretrained_model/config.json) or as a hand-written dict of the
fields that differ from LeRobot's defaults; its "type" field names the
policy unless --type does. The script builds the delta_timestamps
LeRobot's training script would build for it (hitherto.robot.
policy_delta_timestamps), with every observation key the policy asks
nothing for listed at the sample's own frame, which is the frame the
loader gives it, and checks them against the latencies
(hitherto.robot.check_delta_timestamps).

The feature keys come from --feature, else from DATASET/meta/info.json,
else from the config's input_features and output_features. The frame
rate comes from --fps, else from DATASET/meta/info.json.

Exit status: 0 when no input reads a frame that has not arrived, 1 when
one does, 2 when the config cannot be read or its policy is not modelled.
"""

import argparse
import json
import os
import sys

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT)

from hitherto import robot  # noqa: E402


def _pairs(items, what, ap):
    out = {}
    for item in items:
        key, sep, value = item.partition("=")
        if not sep or not key or not value:
            ap.error("%s takes KEY=VALUE, not %r" % (what, item))
        out[key] = value
    return out


def _span(offsets, fps):
    frames = [round(o * fps) for o in offsets]
    if len(frames) > 2 and frames == list(range(frames[0], frames[0] + len(frames))):
        return "frames %+d to %+d (%d)" % (frames[0], frames[-1], len(frames))
    return "frame%s %s" % ("" if len(frames) == 1 else "s", ", ".join("%+d" % f for f in frames))


def main(argv=None):
    ap = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    ap.add_argument("config", metavar="CONFIG.json", help="the policy's config.json")
    ap.add_argument("--type", default=None, help="the policy type, when the config has no type field")
    ap.add_argument("--fps", type=float, default=None, help="the dataset's frame rate")
    ap.add_argument("--dataset", default=None, metavar="DATASET",
                    help="a LeRobot dataset folder; its meta/info.json gives the feature keys and fps")
    ap.add_argument("--feature", action="append", default=[], metavar="KEY",
                    help="a dataset feature key; repeat for each")
    ap.add_argument("--latency", action="append", default=[], metavar="KEY=DURATION",
                    help="how late an input arrives, such as observation.images.front=40ms (a bare "
                         "number is seconds); repeat for each input. An input not given is taken as on time")
    ap.add_argument("--rename", action="append", default=[], metavar="DATASET_KEY=POLICY_KEY",
                    help="a dataset key the policy knows under another name (LeRobot's --rename_map)")
    args = ap.parse_args(argv)
    latency = _pairs(args.latency, "--latency", ap)
    for key, value in latency.items():
        try:  # a bare number is seconds
            latency[key] = float(value)
        except ValueError:
            pass
    rename = _pairs(args.rename, "--rename", ap)

    try:
        with open(args.config) as f:
            config = json.load(f)
    except (OSError, ValueError) as problem:
        print("%s: cannot read the config: %s" % (args.config, problem))
        return 2
    if not isinstance(config, dict):
        print("%s: a config is a JSON object, not %s" % (args.config, type(config).__name__))
        return 2
    policy_type = args.type or config.get("type")
    if not policy_type:
        print("%s: the config has no type field; pass --type" % args.config)
        return 2

    info = {}
    if args.dataset:
        path = os.path.join(args.dataset, "meta", "info.json")
        try:
            with open(path) as f:
                info = json.load(f)
        except (OSError, ValueError) as problem:
            print("%s: cannot read %s: %s" % (args.dataset, path, problem))
            return 2
    fps = args.fps if args.fps is not None else info.get("fps")
    if fps is None:
        print("no frame rate: pass --fps or --dataset")
        return 2
    features = list(args.feature) or list(info.get("features", {})) or \
        list(config.get("input_features") or {}) + list(config.get("output_features") or {})
    if not features:
        print("no feature keys: pass --feature or --dataset, or use a config with input_features")
        return 2

    try:
        delta = robot.policy_delta_timestamps(policy_type, fps, features, config, rename_map=rename or None)
        if not delta:
            print("policy %s asks the loader for nothing on these features" % policy_type)
            return 0
        report = robot.check_delta_timestamps(delta, fps, latency=latency or None)
    except (TypeError, ValueError) as problem:
        print("%s: %s" % (args.config, problem))
        return 2

    print("policy %s (as in lerobot %s) at %g fps:" % (policy_type, robot.LEROBOT_VERSION, fps))
    for key, offsets in delta.items():
        print("  %-34s %s" % (key, _span(offsets, fps)))
    sys.stdout.write(report.text())
    return 0 if report.ok else 1


if __name__ == "__main__":
    sys.exit(main())
