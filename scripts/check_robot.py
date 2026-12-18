#!/usr/bin/env python3
"""Robot inputs with a delay: the changed-future test with latency.

`examples/robot_policy.hto` declares each input with the delay before it
reaches the policy: a camera detection 40 ms late, a joint encoder 2 ms
late, the policy's own command on time. A row stamped s is then known at
s plus its input's lag, and a feature row at t may read only rows known by
t. This checks that rule on invented robot data, the way the lag rule is
checked for market data:

  1. For cuts across an invented episode, every input row that becomes
     known after the cut is changed (its value rewritten). Every feature
     row stamped at or before the cut must come out the same, to the bit.
  2. The refused program `examples/leak_robot_unaligned.hto`, compiled as
     a pipeline would that declares the camera on time, fails the same test
     when the data has the camera's true 40 ms delay: its row read at the
     exposure time is not yet known. So the test can see the leak the
     checker refuses.
  3. The streaming backend replays the same data, row by row in the order
     the rows become known, and gives the same rows as pandas.

Run from the repository: python3 scripts/check_robot.py
"""

import os
import sys

import numpy as np
import pandas as pd

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT)
sys.path.insert(0, os.path.join(ROOT, "runtime"))

import hitherto  # noqa: E402

MS = 1_000_000
START = pd.Timestamp("2026-12-18 08:00:00", tz="UTC")


def invented_episode(seed=0, seconds=20):
    """A camera at about 30 Hz with jitter and two dropped stretches, a
    joint encoder at about 500 Hz, and a command at 10 Hz that is not sent
    on the tick exactly."""
    rng = np.random.default_rng(seed)
    end = seconds * 1000

    def stamps(period_ms, jitter_ms, drop=None):
        t, out = 0.0, []
        while t < end:
            t += period_ms + rng.uniform(-jitter_ms, jitter_ms)
            if drop and any(a <= t < b for a, b in drop):
                continue
            out.append(t)
        return START + pd.to_timedelta(np.round(np.array(out) * MS).astype("int64"), unit="ns")

    cam_t = stamps(33.3, 4.0, drop=[(5200, 5600), (13000, 13150)])
    joint_t = stamps(2.0, 0.3)
    cmd_t = stamps(100.0, 6.0)
    x = np.cumsum(rng.normal(0, 0.004, len(cam_t)))
    q = 0.5 + np.cumsum(rng.normal(0, 0.0005, len(joint_t)))
    u = rng.normal(0, 0.02, len(cmd_t))
    return {
        "cam_x": pd.Series(x, index=cam_t),
        "joint": pd.Series(q, index=joint_t),
        "cmd": pd.Series(u, index=cmd_t),
    }


def input_lags(program):
    """The declared lag of each input, in nanoseconds."""
    lags = {}
    for name in program.inputs:
        text = program.types[name]  # e.g. "Stream[event, lag 40ms]"
        lags[name] = pd.Timedelta(text.split("lag ")[1].rstrip("]")).value
    return lags


def compile_on_time(path):
    """Compile a refused program with every input declared on time (lag 0),
    as a pipeline that stamps rows when they happened and forgets the delay
    would. The checker then accepts it. Used only to show that the test can
    see what the checker refuses, with the true lags applied to the data."""
    import re
    with open(path) as f:
        source = re.sub(r"lag \d+ms", "lag 0ms", f.read())
    return hitherto.compile(source, os.path.basename(path))


def changed_after(inputs, lags, cut_ns, seed):
    """Every input row known after the cut gets a new value."""
    rng = np.random.default_rng(seed)
    out = {}
    for name, s in inputs.items():
        known = s.index.as_unit("ns").asi8 + lags[name]
        later = known > cut_ns
        values = s.to_numpy(dtype="float64").copy()
        values[later] = values[later] * rng.uniform(0.5, 1.5, int(later.sum())) + rng.normal(0, 1.0, int(later.sum()))
        out[name] = pd.Series(values, index=s.index)
    return out


def rows_up_to(series, cut_ns):
    return series[series.index.as_unit("ns").asi8 <= cut_ns]


def same(a, b):
    return a.index.equals(b.index) and np.array_equal(a.to_numpy(float), b.to_numpy(float), equal_nan=True)


def changed_future(program, inputs, cuts, seed=0, lags=None):
    """(cuts tried, feature rows compared, (feature, cut) pairs that moved).
    `lags` are the true delays of the inputs; by default the declared ones."""
    lags = lags or input_lags(program)
    base = program.run(**inputs)["features"]
    compared, moved = 0, []
    for i, cut in enumerate(cuts):
        cut_ns = cut.value
        after = program.run(**changed_after(inputs, lags, cut_ns, seed * 1000 + i))["features"]
        for name, s in base.items():
            a, b = rows_up_to(s, cut_ns), rows_up_to(after[name], cut_ns)
            compared += len(a)
            if not same(a, b):
                moved.append((name, cut))
    return len(cuts), compared, moved


def stream_parity(path, inputs):
    """Rows of the streaming backend, pushed in the order they become known,
    against pandas. Returns (rows compared, rows that differ)."""
    batch = hitherto.compile_file(path).run(**inputs)["features"]
    program = hitherto.compile_file(path, backend="stream")
    got = program.stream().replay(**inputs)
    compared, differ = 0, 0
    for name, s in batch.items():
        rows = got[name]
        ts = [t for t, _ in rows]
        vals = np.array([v for _, v in rows], dtype="float64")
        want_ts = s.index.as_unit("ns").asi8.tolist()
        if ts != want_ts:
            differ += max(len(ts), len(want_ts))
            continue
        want = s.to_numpy(dtype="float64")
        ok = (vals == want) | (np.isnan(vals) & np.isnan(want)) | (np.abs(vals - want) <= 1e-12 * np.maximum(1.0, np.abs(want)))
        compared += len(want)
        differ += int((~ok).sum())
    return compared, differ


def main():
    path = os.path.join(ROOT, "examples", "robot_policy.hto")
    leak = os.path.join(ROOT, "examples", "leak_robot_unaligned.hto")
    program = hitherto.compile_file(path)
    ok = True
    total_cuts = total_rows = 0
    for seed in range(4):
        inputs = invented_episode(seed)
        cuts = [START + pd.Timedelta(ms, unit="ms") for ms in np.linspace(1500, 18500, 12).round()]
        n, rows, moved = changed_future(program, inputs, cuts, seed)
        total_cuts += n
        total_rows += rows
        if moved:
            ok = False
            print("robot_policy: seed %d, %d (feature, cut) pairs moved, first %s" % (seed, len(moved), moved[0]))
    print("1. robot_policy.hto: %d cuts over 4 invented episodes, %d feature rows at or before the cut, none moved"
          % (total_cuts, total_rows) if ok else "1. robot_policy.hto FAILED the changed-future test")

    unaligned = compile_on_time(leak)
    true_lags = input_lags(hitherto.compile_file(path))
    seen = 0
    for seed in range(4):
        inputs = invented_episode(seed)
        cuts = [START + pd.Timedelta(ms, unit="ms") for ms in np.linspace(1500, 18500, 12).round()]
        _, _, moved = changed_future(unaligned, {k: inputs[k] for k in ("cam_x", "cmd")}, cuts, seed, lags=true_lags)
        seen += sum(1 for name, _ in moved if name == "seen_x")
    print("2. leak_robot_unaligned.hto, compiled as if the camera were on time: `seen_x` moved before the cut at %d of 48 cuts" % seen)
    if seen == 0:
        ok = False

    compared = differ = 0
    for seed in range(4):
        c, d = stream_parity(path, invented_episode(seed))
        compared, differ = compared + c, differ + d
    print("3. streaming backend against pandas: %d feature rows, %d differ" % (compared, differ))
    if differ or not compared:
        ok = False

    print("ALL GOOD" if ok else "FAILED")
    return 0 if ok else 1


if __name__ == "__main__":
    sys.exit(main())
