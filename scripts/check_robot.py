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
  3. The streaming backend replays the same data, row by row in time
     order, and gives the same rows as pandas.
  4. hitherto.robot.check_delta_timestamps on worked cases (ACT's default
     loader at 10 fps with a 40 ms camera, action history as an input, a
     latency of exactly one frame, offsets off the frame grid, a zero
     fps, chunk or observation count refused, the first usable frame and
     usable_indices against LeRobot's clamp, latency_from_ages), and on
     20,000 random cases against the rule itself: every offset it accepts
     or suggests is at most minus the latency, it refuses exactly the
     offsets that are not, and a suggestion moves back no further than it
     must.
  5. Planted bugs: eight wrong versions of hitherto/robot.py, each of which
     must fail (4).
  6. hitherto.robot.audit_lerobot on small LeRobot folders written here:
     one whose timestamps are frame_index / fps, one with real, jittered
     timestamps and a dropped frame. It must tell them apart, count the
     dropped frame, and find ACT's loader leaky with a 40 ms camera.

Run from the repository: python3 scripts/check_robot.py
"""

import math
import os
import random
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
    """Rows of the streaming backend, replayed in time order, against
    pandas. Returns (rows compared, rows that differ)."""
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


def load_robot(source=None):
    """hitherto/robot.py as a module, or a changed copy of its source."""
    import types
    path = os.path.join(ROOT, "hitherto", "robot.py")
    if source is None:
        with open(path) as f:
            source = f.read()
    module = types.ModuleType("robot_under_test")
    exec(compile(source, path, "exec"), module.__dict__)
    return module


def delta_cases(robot):
    """Worked cases. Returns a list of what went wrong."""
    wrong = []
    lat = {"observation.images.front": "40ms", "observation.state": "2ms"}
    act = robot.act_delta_timestamps(10, ["observation.images.front", "observation.state"], 20)
    rep = robot.check_delta_timestamps(act, 10, latency=lat)
    if rep.ok:
        wrong.append("ACT's loader with a 40 ms camera was accepted")
    if rep.aligned.get("observation.images.front") != [-0.1] or rep.aligned.get("observation.state") != [-0.1]:
        wrong.append("ACT at 10 fps: aligned inputs %r, want [-0.1] each" % (rep.aligned,))
    if rep.aligned.get("action") != act["action"]:
        wrong.append("the action chunk was moved, and labels may read ahead")
    if abs(rep.horizon_s - 1.9) > 1e-9:
        wrong.append("horizon %r, want 1.9" % rep.horizon_s)
    again = robot.check_delta_timestamps(rep.aligned, 10, latency=lat)
    if not again.ok:
        wrong.append("the suggested offsets are themselves refused")
    # Two observation steps at 30 fps with a 50 ms camera: two frames back.
    two = robot.check_delta_timestamps({"cam": [-1 / 30, 0.0], "action": [0.0]}, 30, latency={"cam": "50ms"})
    if [round(o * 30) for o in two.aligned["cam"]] != [-3, -2]:
        wrong.append("50 ms at 30 fps: aligned %r, want frames [-3, -2]" % two.aligned["cam"])
    # A latency of exactly one frame: the frame one back has just arrived.
    one = robot.check_delta_timestamps({"cam": [-0.1], "action": [0.0]}, 10, latency={"cam": "100ms"})
    if not one.ok:
        wrong.append("a latency of exactly one frame refused the frame one back")
    # The policy's own past commands are an input known at once; the
    # current one is not known before it is chosen.
    hist = robot.check_delta_timestamps({"cam": [-0.1], "action": [0.0, 0.1], "past_action": [-0.2, -0.1]}, 10,
                                        latency={"cam": "40ms", "past_action": 0})
    if not hist.ok:
        wrong.append("past commands at -0.2 and -0.1 s with no latency were refused")
    cur = robot.check_delta_timestamps({"past_action": [0.0]}, 10, latency={"past_action": 0})
    if not cur.ok:
        wrong.append("an on-time input at offset 0 was refused")
    # Off the grid.
    off = robot.check_delta_timestamps({"cam": [-0.05], "action": [0.0]}, 10, latency={"cam": "10ms"})
    if off.ok or not off.keys["cam"].off_grid:
        wrong.append("an offset half a frame off the grid was accepted")
    # No latency given: assumed on time, and said so.
    assumed = robot.check_delta_timestamps({"cam": [0.0], "action": [0.0]}, 10)
    if not assumed.ok or assumed.assumed != ["cam"]:
        wrong.append("an input with no latency was not listed as assumed on time")
    try:
        robot.check_delta_timestamps({"cam": [0.0]}, 10, latency={"camera": "40ms"})
        wrong.append("a latency for a key that is not asked for was accepted")
    except ValueError:
        pass
    for fps, chunk, n_obs in ((0, 5, 1), (10, 0, 1), (10, 5, 0)):
        try:
            robot.act_delta_timestamps(fps, ["cam"], chunk, n_obs_steps=n_obs)
            wrong.append("act_delta_timestamps(fps=%r, chunk_size=%r, n_obs_steps=%r) was accepted"
                         % (fps, chunk, n_obs))
        except ValueError:
            pass
    # LeRobot's positional order is (delta_timestamps, fps, tolerance_s): a number third must not pass as a latency.
    try:
        robot.check_delta_timestamps({"cam": [0.0]}, 10, 1e-4)
        wrong.append("a number passed where the latency dict goes was accepted")
    except TypeError:
        pass
    # The off-grid rule against LeRobot's own (lerobot.datasets.feature_utils.check_delta_timestamps):
    # abs(ts * fps - round(ts * fps)) / fps <= tolerance_s.
    rng = random.Random(7)
    for _ in range(2000):
        fps = rng.choice([5, 10, 15, 30, 50])
        ts = rng.randint(-10, 10) / fps + rng.uniform(-3e-4, 3e-4)
        lerobot_ok = abs(ts * fps - round(ts * fps)) / fps <= 1e-4
        ours = robot.check_delta_timestamps({"cam": [ts], "action": [0.0]}, fps, latency={"cam": 0})
        if lerobot_ok == bool(ours.keys["cam"].off_grid):
            wrong.append("off-grid rule differs from LeRobot's at %r s, %r fps" % (ts, fps))
            break
    # Episode starts: the first frame a sample may start from, and the positions to train on.
    for lat_text, want in (("40ms", 1), ("150ms", 2), ("0ms", 0)):
        r = robot.check_delta_timestamps(act, 10, latency={"observation.images.front": lat_text,
                                                           "observation.state": "0ms"})
        if r.first_usable_frame != want:
            wrong.append("first usable frame %d with a %s camera at 10 fps, want %d"
                         % (r.first_usable_frame, lat_text, want))
    early = robot.check_delta_timestamps({"cam": [-0.2], "action": [0.0]}, 10, latency={"cam": "40ms"})
    if early.first_usable_frame != 1:
        wrong.append("an offset already two frames back with a 40 ms camera gave first usable frame %d, want 1"
                     % early.first_usable_frame)
    if robot.usable_indices([3, 1, 4], 1) != [1, 2, 5, 6, 7] or robot.usable_indices([2, 2], 0) != [0, 1, 2, 3]:
        wrong.append("usable_indices on worked cases: %r" % (robot.usable_indices([3, 1, 4], 1),))
    for bad in (([3], -1), ([3.5], 1), ([3], 1.5)):
        try:
            robot.usable_indices(*bad)
            wrong.append("usable_indices%r was accepted" % (bad,))
        except ValueError:
            pass
    # Against LeRobot's own clamp (dataset_reader._get_query_indices):
    #   max(ep_start, min(ep_end - 1, abs_idx + delta)) for delta in delta_idx
    # A sample is safe when every input frame it is given has arrived by its own frame.
    rng2 = random.Random(11)
    for _ in range(300):
        fps = rng2.choice([5, 10, 30])
        lat = rng2.choice([0, 0.002, 0.04, 0.05, 0.1, 0.15, 0.3])
        steps = rng2.randint(1, 3)
        dt = {"cam": [-(steps - 1 - i) / fps for i in range(steps)], "action": [0.0, 1 / fps]}
        r = robot.check_delta_timestamps(dt, fps, latency={"cam": lat})
        idx = [round(o * fps) for o in r.aligned["cam"]]
        fb = math.ceil(lat * fps - 1e-4 * fps)
        lengths = [rng2.randint(0, 6) for _ in range(rng2.randint(1, 4))]
        want, start = [], 0
        for n in lengths:
            for p in range(n):
                got = [max(start, min(start + n - 1, start + p + d)) - start for d in idx]
                if all(q <= p - fb for q in got):
                    want.append(start + p)
            start += n
        if robot.usable_indices(lengths, r.first_usable_frame) != want:
            wrong.append("usable_indices differs from LeRobot's clamp: fps %r, latency %r, offsets %r, lengths %r"
                         % (fps, lat, r.aligned["cam"], lengths))
            break
    # A declared latency from measured ages: the smallest age covering the quantile.
    ms = [i / 1000 for i in range(1, 101)]
    lr = robot.latency_from_ages(ms, 0.99)
    if (abs(lr.latency_s - 0.099) > 1e-12, lr.exceed, lr.count) != (False, 1, 100) or lr.frames(10) != 1:
        wrong.append("ages 1..100 ms at 99%%: declared %r, %d later of %d" % (lr.latency_s, lr.exceed, lr.count))
    if robot.latency_from_ages(ms, 1.0).latency_s != 0.1 or robot.latency_from_ages([0.1, float("nan")], 0.5).count != 1:
        wrong.append("latency_from_ages at 100% or with a missing age")
    for bad in (([], 0.99), ([0.01], 0), ([0.01], 1.5), ([-0.01], 0.99), ([float("inf")], 0.99)):
        try:
            robot.latency_from_ages(*bad)
            wrong.append("latency_from_ages%r was accepted" % (bad,))
        except ValueError:
            pass
    rng3 = random.Random(5)
    for _ in range(500):
        ages = [round(rng3.expovariate(1 / 0.02), rng3.choice([3, 6])) for _ in range(rng3.randint(1, 60))]
        q = rng3.choice([0.5, 0.9, 0.95, 0.99, 1.0])
        lr = robot.latency_from_ages(ages, q)
        later = sum(a > lr.latency_s for a in ages)
        smaller = [a for a in ages if a < lr.latency_s]
        if (lr.latency_s not in ages or later != lr.exceed or later > (1 - q) * len(ages) + 1e-9
                or (smaller and sum(a > max(smaller) for a in ages) <= (1 - q) * len(ages) + 1e-9)):
            wrong.append("latency_from_ages is not the smallest age covering %r of %r" % (q, sorted(ages)))
            break
        # The input moves back by whole frames, so the frames read too early are those older than that.
        fps = rng3.choice([5, 10, 30, 50])
        back = next(k for k in range(10000) if k / fps >= lr.latency_s - 1e-4 - 1e-12)
        if lr.frames(fps) != back or lr.early_at(fps) != sum(a > back / fps + 1e-4 for a in ages):
            wrong.append("early_at(%r) is %d for %r of %r" % (fps, lr.early_at(fps), q, sorted(ages)))
            break
    # scripts/frame_log_latency.py on a written log: a blank age is skipped, a negative one is
    # left out and counted, and the quantiles come from latency_from_ages.
    import contextlib
    import importlib.util
    import io
    import tempfile
    spec = importlib.util.spec_from_file_location("frame_log_cli",
                                                  os.path.join(ROOT, "scripts", "frame_log_latency.py"))
    cli = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(cli)
    with tempfile.TemporaryDirectory() as tmp:
        log = os.path.join(tmp, "log.csv")
        with open(log, "w") as f:
            f.write("episode_index,frame_index,pose_age_ms\n0,0,\n0,1,10\n0,2,20\n0,3,-5\n0,4,30\n0,5,400\n")
        printed = io.StringIO()
        with contextlib.redirect_stdout(printed):
            code = cli.main([log, "--column", "pose_age_ms", "--quantile", "0.75", "--fps", "10"])
        text = printed.getvalue()
        if code != 0 or "4 with an age" not in text or "left out 1 negative age" not in text \
                or "declare 30 ms: 3 of 4 frames" not in text or "1 frame back at 10 fps, 1 read before they arrived" not in text:
            wrong.append("frame_log_latency.py printed:\n" + text)
    try:
        rep.raise_if_leaky()
        wrong.append("raise_if_leaky did not raise")
    except robot.LeakyTimestamps:
        pass
    return wrong


def delta_property(robot, n=20000, seed=0):
    """Random cases against the rule. Returns the first counterexample or None."""
    import random
    rng = random.Random(seed)
    for _ in range(n):
        fps = rng.choice([5, 10, 15, 20, 30, 50, 100])
        lat = rng.choice([0, 0.001, 0.002, 0.033, 0.04, 0.05, 0.1, 0.15, 0.2, 0.3])
        if rng.random() < 0.3:
            lat = rng.randint(0, 10) / fps  # whole frames, where rounding matters most
        offsets = sorted({rng.randint(-5, 3) / fps for _ in range(rng.randint(1, 4))})
        rep = robot.check_delta_timestamps({"obs": offsets, "action": [0.0]}, fps, latency={"obs": lat})
        key = rep.keys["obs"]
        aligned = rep.aligned["obs"]
        should_refuse = any(o + lat > 1e-9 for o in offsets)
        if bool(key.late) != should_refuse:
            return ("refuses %r" % key.late, fps, lat, offsets)
        if any(o + lat > 1e-9 for o in aligned):
            return ("suggests an offset that has not arrived", fps, lat, offsets, aligned)
        if should_refuse and max(aligned) + 1.0 / fps + lat <= 1e-9:
            return ("moves back further than it must", fps, lat, offsets, aligned)
        if not should_refuse and aligned != offsets:
            return ("moves offsets that were fine", fps, lat, offsets, aligned)
    return None


PLANTED = [
    ("the latency rounded down to a whole frame, not up",
     "frames_back = math.ceil(lat * fps - tolerance_s * fps)", "frames_back = math.floor(lat * fps)"),
    ("the latency ignored", "lat = _seconds(latency[key], \"latency[%r]\" % key) if declared else 0.0",
     "lat = 0.0"),
    ("actions treated as inputs", "if key in labels:", "if key in ():"),
    ("the shift worked out from the earliest offset", "shift = math.ceil((max(offsets) - latest_ok)",
     "shift = math.ceil((min(offsets) - latest_ok)"),
    ("a frame exactly at the boundary counted as not arrived",
     "frames_back = math.ceil(lat * fps - tolerance_s * fps)", "frames_back = math.floor(lat * fps) + 1"),
    ("the declared latency taken one sample low",
     "latency = values[max(math.ceil(quantile * n - 1e-9), 1) - 1]",
     "latency = values[max(math.ceil(quantile * n - 1e-9), 1) - 2]"),
    ("the frames read too early counted against the latency, not whole frames",
     "bisect.bisect_right(self.ages, self.frames(fps) / float(fps) + 1e-4)",
     "bisect.bisect_right(self.ages, self.latency_s)"),
    ("the first usable frame from the deepest offset",
     "round(-r.latest_ok_s * fps) for r in keys.values()", "round(-min(r.aligned) * fps) for r in keys.values()"),
]


def write_lerobot(folder, timestamps_by_episode, fps=10):
    """A minimal LeRobot v3 folder: meta/info.json and one data file."""
    import json
    os.makedirs(os.path.join(folder, "meta"), exist_ok=True)
    os.makedirs(os.path.join(folder, "data", "chunk-000"), exist_ok=True)
    info = {"codebase_version": "v3.0", "fps": fps, "features": {
        "observation.images.front": {"dtype": "video"}, "observation.state": {"dtype": "float32"},
        "action": {"dtype": "float32"}, "timestamp": {}, "frame_index": {}, "episode_index": {}, "index": {}}}
    with open(os.path.join(folder, "meta", "info.json"), "w") as f:
        json.dump(info, f)
    rows = []
    for ep, stamps in enumerate(timestamps_by_episode):
        for i, (frame, t) in enumerate(stamps):
            rows.append({"episode_index": ep, "frame_index": frame, "timestamp": float(t)})
    pd.DataFrame(rows).to_parquet(os.path.join(folder, "data", "chunk-000", "file-000.parquet"), index=False)


def audit_cases(robot):
    import tempfile
    wrong = []
    with tempfile.TemporaryDirectory() as tmp:
        plain = os.path.join(tmp, "plain")
        write_lerobot(plain, [[(i, i / 10) for i in range(30)], [(i, i / 10) for i in range(25)]])
        a = robot.audit_lerobot(plain)
        if not a.synthetic_clock or a.uneven_steps or a.episodes != 2 or a.frames != 55:
            wrong.append("plain dataset: synthetic %s, uneven %d, %d episodes, %d frames"
                         % (a.synthetic_clock, a.uneven_steps, a.episodes, a.frames))
        if a.input_keys != ["observation.images.front", "observation.state"] or a.label_keys != ["action"]:
            wrong.append("plain dataset: inputs %r, labels %r" % (a.input_keys, a.label_keys))
        rng = np.random.default_rng(3)
        real = [(i, i / 10 + rng.uniform(-0.004, 0.004)) for i in range(30) if i != 12]
        jittered = os.path.join(tmp, "jittered")
        write_lerobot(jittered, [[(k, t) for k, (_, t) in enumerate(real)]])
        b = robot.audit_lerobot(jittered, latency={"observation.images.front": "40ms"}, chunk_size=10)
        if b.synthetic_clock:
            wrong.append("jittered dataset read as frame_index / fps")
        if b.uneven_steps < 1:
            wrong.append("the dropped frame was not counted")
        if b.loader is None or b.loader.ok or b.loader.aligned["observation.images.front"] != [-0.1]:
            wrong.append("ACT's loader with a 40 ms camera was not refused with [-0.1] suggested")
        # Episode starts: with one frame back, the first sample of each episode is clamped onto
        # its own, unarrived frame; with 150 ms at 10 fps (two frames back), the first two.
        c = robot.audit_lerobot(plain, latency={"observation.images.front": "40ms"}, chunk_size=10)
        if (c.first_usable_frame, c.start_leaks) != (1, 2):
            wrong.append("40 ms at 10 fps: first usable frame %d, %d start samples, want 1 and 2"
                         % (c.first_usable_frame, c.start_leaks))
        d = robot.audit_lerobot(plain, latency={"observation.images.front": "150ms"}, chunk_size=10)
        if (d.first_usable_frame, d.start_leaks) != (2, 4):
            wrong.append("150 ms at 10 fps: first usable frame %d, %d start samples, want 2 and 4"
                         % (d.first_usable_frame, d.start_leaks))
        short = os.path.join(tmp, "short")
        write_lerobot(short, [[(0, 0.0)], [(i, i / 10) for i in range(5)]])
        e = robot.audit_lerobot(short, latency={"observation.images.front": "150ms"}, chunk_size=3)
        if e.start_leaks != 3:
            wrong.append("a one-frame episode counted %d start samples with its neighbour, want 3" % e.start_leaks)
        f = robot.audit_lerobot(plain, chunk_size=10)
        if f.start_leaks or f.first_usable_frame:
            wrong.append("inputs on time still counted %d start samples" % f.start_leaks)
        # The command line writes the usable positions: two episodes of 30 and 25 frames, one
        # frame back, so every position except 0 and 30.
        import contextlib
        import importlib.util
        import io
        spec = importlib.util.spec_from_file_location("audit_cli", os.path.join(ROOT, "scripts", "audit_lerobot.py"))
        cli = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(cli)
        out = os.path.join(tmp, "keep.txt")
        with contextlib.redirect_stdout(io.StringIO()):
            cli.main([plain, "--latency", "observation.images.front=40ms", "--chunk", "10", "--indices", out])
        with open(out) as f:
            kept = [int(line) for line in f]
        if kept != [i for i in range(55) if i not in (0, 30)]:
            wrong.append("audit_lerobot.py --indices wrote %d positions, first %r" % (len(kept), kept[:3]))
        try:
            with contextlib.redirect_stderr(io.StringIO()):
                cli.main([plain, plain, "--chunk", "10", "--indices", out])
            wrong.append("--indices with two datasets was accepted")
        except SystemExit:
            pass
        try:
            robot.audit_lerobot(plain, latency={"observation.camera": "40ms"}, chunk_size=10)
            wrong.append("a latency for a key the dataset does not have was accepted")
        except ValueError:
            pass
    return wrong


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

    robot = load_robot()
    wrong = delta_cases(robot)
    counter = delta_property(robot)
    for w in wrong:
        print("   " + w)
    if counter:
        print("   counterexample: %r" % (counter,))
    print("4. check_delta_timestamps: %d worked cases wrong, 20000 random cases %s"
          % (len(wrong), "pass" if counter is None else "FAIL"))
    if wrong or counter:
        ok = False

    with open(os.path.join(ROOT, "hitherto", "robot.py")) as f:
        source = f.read()
    missed = 0
    for name, old, new in PLANTED:
        if source.count(old) != 1:
            print("   planted bug %r: its line is not in hitherto/robot.py once" % name)
            missed += 1
            continue
        try:
            bugged = load_robot(source.replace(old, new))
            caught = bool(delta_cases(bugged)) or delta_property(bugged, n=4000) is not None
        except Exception:  # a bug that breaks the module outright is caught too
            caught = True
        print("   %-55s %s" % (name, "caught" if caught else "MISSED"))
        missed += not caught
    print("5. planted bugs: %d of %d caught" % (len(PLANTED) - missed, len(PLANTED)))
    if missed:
        ok = False

    try:
        import pyarrow  # noqa: F401  (pandas needs it to write the small datasets)
    except ImportError:
        print("6. audit_lerobot: skipped, pyarrow is not installed")
    else:
        wrong = audit_cases(robot)
        for w in wrong:
            print("   " + w)
        print("6. audit_lerobot on written datasets: %d cases wrong" % len(wrong))
        if wrong:
            ok = False

    print("ALL GOOD" if ok else "FAILED")
    return 0 if ok else 1


if __name__ == "__main__":
    sys.exit(main())
