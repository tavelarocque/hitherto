#!/usr/bin/env python3
"""Check hitherto.robot.audit_aligned on small LeRobot v3 datasets written here.

A source dataset is written with random float columns (so every column's
shift is unique), two video keys and LeRobot's metadata layout (meta/info.json,
meta/stats.json, meta/episodes and data parquet files). An aligned copy is
made from it by a few-line helper below, the way an aligner pairs each action
with observations d frames older, and then broken in one way at a time.

  1. A correct copy: every column's shift found, each input d frames older
     than the action, no problem; a latency needing d frames is covered and
     one needing d + 1 is late.
  2. Copies with one thing wrong, each of which must be reported: stats.json
     or the per-episode stats left from the source, dataset_from/to_index or
     an episode length not renumbered, info.json's total_frames left, index
     or timestamps not renumbered, an episode dropped, a label left behind
     (the labels move apart), the state moved with the action (no
     separation), a video's range cut short of its decode times, a column
     scrambled (no single shift).
  3. 300 random copies: random lengths, delays and a shift per input; the
     shifts and separations found are the ones made.
  4. scripts/audit_aligned.py on a written pair: exit 0, 1 and 2.
  5. Planted bugs: wrong versions of hitherto/robot.py, each of which must
     fail (1), (2) or (3).

Run from the repository: python3 scripts/check_robot_aligned.py
"""

import contextlib
import copy
import io
import json
import os
import random
import shutil
import sys
import tempfile
import types

import numpy as np
import pandas as pd

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT)
sys.path.insert(0, os.path.join(ROOT, "scripts"))

FPS = 10
VIDEOS = ("observation.images.front", "observation.images.wrist")
LABELS = ("action", "next.reward", "next.done", "complementary_info.discrete_penalty")
STATS = ("min", "max", "mean", "std", "count")


def load_robot(source=None):
    path = os.path.join(ROOT, "hitherto", "robot.py")
    if source is None:
        with open(path) as f:
            source = f.read()
    module = types.ModuleType("hitherto_robot_under_test")
    exec(compile(source, path, "exec"), module.__dict__)
    return module


def _stats(a):
    a = np.asarray(a, dtype=np.float64)
    if a.ndim == 1:
        a = a[:, None]
    return {"min": a.min(0).tolist(), "max": a.max(0).tolist(), "mean": a.mean(0).tolist(),
            "std": a.std(0).tolist(), "count": [len(a)]}


def _array(series):
    v = series.to_numpy()
    return np.stack([np.asarray(x) for x in v]) if len(v) and isinstance(v[0], (list, np.ndarray)) else np.asarray(v)


def numeric_features(frames):
    return [c for c in frames.columns]


def write_dataset(path, frames, episodes, info, video_ranges=None):
    """frames: the data table; episodes: {episode: dict of extra meta}; video_ranges:
    {episode: (from, to)} per video key (same for both keys)."""
    os.makedirs(os.path.join(path, "meta", "episodes", "chunk-000"))
    os.makedirs(os.path.join(path, "data", "chunk-000"))
    frames.to_parquet(os.path.join(path, "data", "chunk-000", "file-000.parquet"), index=False)
    rows = []
    for e, ep in frames.groupby("episode_index", sort=True):
        row = {"episode_index": int(e), "length": len(ep), "dataset_from_index": int(ep["index"].min()),
               "dataset_to_index": int(ep["index"].max()) + 1}
        lo, hi = video_ranges[e]
        for v in VIDEOS:
            row["videos/%s/from_timestamp" % v] = lo
            row["videos/%s/to_timestamp" % v] = hi
        for c in frames.columns:
            for s, val in _stats(_array(ep[c])).items():
                row["stats/%s/%s" % (c, s)] = val
        row.update(episodes.get(int(e), {}))
        rows.append(row)
    pd.DataFrame(rows).to_parquet(os.path.join(path, "meta", "episodes", "chunk-000", "file-000.parquet"), index=False)
    stats = {c: _stats(_array(frames[c])) for c in frames.columns}
    for v in VIDEOS:
        stats[v] = {s: [[[0.5]]] * 3 if s != "count" else [len(frames)] for s in STATS}
    with open(os.path.join(path, "meta", "stats.json"), "w") as f:
        json.dump(stats, f)
    info = dict(info, total_frames=len(frames), total_episodes=int(frames["episode_index"].nunique()))
    with open(os.path.join(path, "meta", "info.json"), "w") as f:
        json.dump(info, f)


def make_source(rng, lengths):
    rows = []
    index = 0
    for e, T in enumerate(lengths):
        for k in range(T):
            rows.append({"action": rng.normal(size=4).astype(np.float32).tolist(),
                         "next.reward": np.float32(rng.normal()), "next.done": bool(k == T - 1),
                         "complementary_info.discrete_penalty": np.float32(rng.normal()),
                         "observation.state": rng.normal(size=6).astype(np.float32).tolist(),
                         "timestamp": np.float32(k / FPS), "frame_index": k, "episode_index": e,
                         "index": index, "task_index": 0})
            index += 1
    frames = pd.DataFrame(rows)
    ranges, t = {}, 0.0
    for e, T in enumerate(lengths):
        ranges[e] = (round(t, 6), round(t + T / FPS, 6))
        t += T / FPS
    info = {"codebase_version": "v3.0", "fps": FPS, "splits": {"train": "0:%d" % len(lengths)},
            "features": {**{c: {"dtype": "float32"} for c in frames.columns},
                         **{v: {"dtype": "video", "shape": [3, 8, 8]} for v in VIDEOS}}}
    return frames, ranges, info


def align(frames, ranges, d, shifts=None, video_shift=0):
    """An aligned copy: in each episode, row k takes column c from source row k + shift[c]
    (labels d and inputs 0 unless shifts says otherwise); videos decode at source frame
    k + video_shift."""
    shifts = shifts or {}
    pieces = []
    for e, ep in frames.groupby("episode_index", sort=True):
        ep = ep.sort_values("frame_index").reset_index(drop=True)
        L = len(ep) - d
        out = ep.iloc[:L].copy()
        for c in frames.columns:
            s = shifts.get(c, d if c in LABELS else 0)
            if c in ("frame_index", "episode_index", "index", "task_index", "timestamp"):
                continue
            out[c] = ep[c].iloc[s:s + L].to_numpy()
        pieces.append(out)
    out = pd.concat(pieces, ignore_index=True)
    out["frame_index"] = out.groupby("episode_index").cumcount().astype("int64")
    out["index"] = np.arange(len(out), dtype="int64")
    out["timestamp"] = (out["frame_index"] / FPS).astype(np.float32)
    new_ranges = {e: (round(lo + video_shift / FPS, 6), hi) for e, (lo, hi) in ranges.items()}
    return out, new_ranges


def write_pair(tmp, rng, lengths=(12, 9, 15), d=2, shifts=None, video_shift=0, edit=None):
    frames, ranges, info = make_source(rng, lengths)
    src, dst = os.path.join(tmp, "src"), os.path.join(tmp, "dst")
    shutil.rmtree(src, ignore_errors=True)
    shutil.rmtree(dst, ignore_errors=True)
    write_dataset(src, frames, {}, info, ranges)
    out, new_ranges = align(frames, ranges, d, shifts, video_shift)
    write_dataset(dst, out, {}, info, new_ranges)
    if edit:
        edit(src, dst, frames, out)
    return src, dst


def _rewrite(dst, part, fn):
    path = os.path.join(dst, *part)
    if path.endswith(".json"):
        with open(path) as f:
            obj = json.load(f)
        obj = fn(obj)
        with open(path, "w") as f:
            json.dump(obj, f)
    else:
        df = fn(pd.read_parquet(path))
        df.to_parquet(path, index=False)


EPS = ("meta", "episodes", "chunk-000", "file-000.parquet")
DATA = ("data", "chunk-000", "file-000.parquet")
INFO = ("meta", "info.json")
STATSJ = ("meta", "stats.json")


def _stale_stats(src, dst, frames, out):
    shutil.copy(os.path.join(src, *STATSJ), os.path.join(dst, *STATSJ))


def _stale_episode_stats(src, dst, frames, out):
    s = pd.read_parquet(os.path.join(src, *EPS))
    _rewrite(dst, EPS, lambda df: df.assign(**{c: s[c] for c in df.columns if c.startswith("stats/action/")}))


def _from_to_left(src, dst, frames, out):
    s = pd.read_parquet(os.path.join(src, *EPS))
    _rewrite(dst, EPS, lambda df: df.assign(dataset_from_index=s["dataset_from_index"], dataset_to_index=s["dataset_to_index"]))


def _length_left(src, dst, frames, out):
    _rewrite(dst, EPS, lambda df: df.assign(length=df["length"] + 2))


def _total_left(src, dst, frames, out):
    _rewrite(dst, INFO, lambda i: dict(i, total_frames=len(frames)))


def _index_left(src, dst, frames, out):
    def f(df):
        df = df.copy()
        df["index"] = df["index"] + df["episode_index"] * 2
        return df
    _rewrite(dst, DATA, f)


def _timestamps_left(src, dst, frames, out):
    def f(df):
        df = df.copy()
        df["timestamp"] = (df["frame_index"] / FPS * 1.5).astype(np.float32)
        return df
    _rewrite(dst, DATA, f)


def _episode_dropped(src, dst, frames, out):
    _rewrite(dst, DATA, lambda df: df[df["episode_index"] != 1].reset_index(drop=True))


def _video_cut(src, dst, frames, out):
    def f(df):
        df = df.copy()
        for v in VIDEOS:
            df["videos/%s/to_timestamp" % v] = df["videos/%s/from_timestamp" % v] + 0.3
        return df
    _rewrite(dst, EPS, f)


def _scrambled(src, dst, frames, out):
    def f(df):
        df = df.copy()
        df["observation.state"] = df["observation.state"].sample(frac=1.0, random_state=3).to_list()
        return df
    _rewrite(dst, DATA, f)


def worked_cases(robot):
    wrong = []
    rng = np.random.default_rng(0)
    with tempfile.TemporaryDirectory() as tmp:
        src, dst = write_pair(tmp, rng, d=2)
        rep = robot.audit_aligned(src, dst)
        want = {**{c: 2 for c in LABELS}, "observation.state": 0, VIDEOS[0]: 0, VIDEOS[1]: 0}
        if rep.shifts != want:
            wrong.append("correct copy: shifts %r, want %r" % (rep.shifts, want))
        if rep.problems or not rep.ok or rep.separation != {"observation.state": 2, VIDEOS[0]: 2, VIDEOS[1]: 2}:
            wrong.append("correct copy: ok %r, separation %r, problems %r" % (rep.ok, rep.separation, rep.problems))
        if (rep.episodes, rep.source_frames, rep.aligned_frames) != (3, 36, 30):
            wrong.append("correct copy: counts %r" % ((rep.episodes, rep.source_frames, rep.aligned_frames),))
        if not any("video range" in n for n in rep.notes):
            wrong.append("correct copy: the unused video frames are not noted: %r" % rep.notes)
        rep = robot.audit_aligned(src, dst, latency={"observation.state": "200ms", VIDEOS[0]: 0.15})
        if not rep.ok or rep.needed != {"observation.state": 2, VIDEOS[0]: 2, VIDEOS[1]: 0}:
            wrong.append("latency of exactly d frames: ok %r, needed %r" % (rep.ok, rep.needed))
        if rep.assumed != [VIDEOS[1]] or "assumed on time (no latency given): " + VIDEOS[1] not in rep.text():
            wrong.append("the input with no latency is not listed as assumed on time: %r" % rep.assumed)
        rep = robot.audit_aligned(src, dst, latency={"observation.state": "201ms"})
        if rep.ok or rep.late != ["observation.state"] or rep.needed["observation.state"] != 3:
            wrong.append("latency needing d + 1 frames: late %r, needed %r" % (rep.late, rep.needed))
        try:
            robot.audit_aligned(src, dst, latency={"observation.statee": "1ms"})
            wrong.append("a latency for a key that is not an input was not refused")
        except ValueError:
            pass

        # A copy whose cameras are decoded one frame later (from_timestamp moved).
        src, dst = write_pair(tmp, rng, d=3, video_shift=1)
        rep = robot.audit_aligned(src, dst)
        if rep.shifts.get(VIDEOS[0]) != 1 or rep.separation.get(VIDEOS[0]) != 2:
            wrong.append("videos moved one frame: shift %r, separation %r" % (rep.shifts.get(VIDEOS[0]), rep.separation))

        for name, edit, needle in (
                ("stats.json left from the source", _stale_stats, "stats.json"),
                ("per-episode stats left from the source", _stale_episode_stats, "per-episode stats"),
                ("dataset_from/to_index not renumbered", _from_to_left, "dataset_from/to_index"),
                ("an episode length not renumbered", _length_left, "meta/episodes says"),
                ("info.json total_frames left", _total_left, "info.json says"),
                ("index not renumbered", _index_left, "index is not"),
                ("timestamps off the grid", _timestamps_left, "timestamp is off"),
                ("an episode dropped", _episode_dropped, "the copy has episodes"),
                ("a video range cut short", _video_cut, "after its video range ends"),
        ):
            src, dst = write_pair(tmp, rng, d=2, edit=edit)
            rep = robot.audit_aligned(src, dst)
            if rep.ok or not any(needle in p for p in rep.problems):
                wrong.append("%s: ok %r, problems %r" % (name, rep.ok, rep.problems))

        src, dst = write_pair(tmp, rng, d=2, shifts={"next.reward": 0})
        rep = robot.audit_aligned(src, dst)
        if rep.ok or not any("labels moved by different amounts" in p for p in rep.problems):
            wrong.append("a label left behind: %r" % rep.problems)
        src, dst = write_pair(tmp, rng, d=2, shifts={"observation.state": 2})
        rep = robot.audit_aligned(src, dst, latency={"observation.state": "10ms"})
        if rep.separation.get("observation.state") != 0 or rep.late != ["observation.state"]:
            wrong.append("the state moved with the action: separation %r, late %r" % (rep.separation, rep.late))
        src, dst = write_pair(tmp, rng, d=2, edit=_scrambled)
        rep = robot.audit_aligned(src, dst)
        if rep.ok or rep.shifts.get("observation.state") is not None:
            wrong.append("a scrambled column: ok %r, shift %r" % (rep.ok, rep.shifts.get("observation.state")))
    return wrong


def random_cases(robot, n=300, seed=1):
    rng = np.random.default_rng(seed)
    pyrng = random.Random(seed)
    with tempfile.TemporaryDirectory() as tmp:
        for case in range(n):
            d = pyrng.randint(1, 4)
            lengths = [pyrng.randint(d + 1, d + 9) for _ in range(pyrng.randint(1, 4))]
            s_state = pyrng.randint(0, d)
            v_shift = pyrng.randint(0, d)
            src, dst = write_pair(tmp, rng, lengths=lengths, d=d, shifts={"observation.state": s_state}, video_shift=v_shift)
            rep = robot.audit_aligned(src, dst)
            want_sep = {"observation.state": d - s_state, VIDEOS[0]: d - v_shift, VIDEOS[1]: d - v_shift}
            if rep.problems or rep.separation != want_sep or rep.shifts["action"] != d:
                return (case, d, lengths, s_state, v_shift, rep.shifts, rep.separation, rep.problems)
    return None


def cli_cases():
    import audit_aligned as cli
    wrong = []
    rng = np.random.default_rng(5)
    with tempfile.TemporaryDirectory() as tmp:
        src, dst = write_pair(tmp, rng, d=2)

        def run(*argv):
            out = io.StringIO()
            with contextlib.redirect_stdout(out), contextlib.redirect_stderr(out):
                try:
                    code = cli.main(list(argv))
                except SystemExit as e:
                    code = e.code
            return code, out.getvalue()

        code, text = run(src, dst, "--latency", "observation.state=150ms")
        if code != 0 or "observation.state is 2 frames older than the action; its latency needs 2: covers" not in text:
            wrong.append("a covered latency: exit %r\n%s" % (code, text))
        code, text = run(src, dst, "--latency", "observation.state=0.25")
        if code != 1 or "LATE" not in text:
            wrong.append("a late latency in seconds: exit %r\n%s" % (code, text))
        code, text = run(src, os.path.join(tmp, "missing"))
        if code != 2:
            wrong.append("a missing folder: exit %r\n%s" % (code, text))
        code, text = run(src, dst, "--latency", "observation.nope=1ms")
        if code != 2:
            wrong.append("a latency for an unknown key: exit %r\n%s" % (code, text))
    return wrong


PLANTED = [
    ("the separation taken the wrong way round",
     "separation[c] = shifts[action] - shifts[c]", "separation[c] = shifts[c] - shifts[action]"),
    ("the frames a latency needs rounded down",
     "needed[c] = max(0, math.ceil(lat * fps - tolerance_s * fps))", "needed[c] = max(0, math.floor(lat * fps))"),
    ("the last possible shift not tried",
     "for s in range(n - m + 1):", "for s in range(n - m):"),
    ("std with one degree of freedom less",
     '"std": a.std(axis=0)', '"std": a.std(axis=0, ddof=1)'),
    ("decode times past the video range not checked",
     "if len(t_dst) and t_dst[-1] > end + tolerance_s:", "if False:"),
    ("dataset_from/to_index not checked",
     "if (int(row[\"dataset_from_index\"]), int(row[\"dataset_to_index\"])) != (lo, hi):", "if False:"),
]


def main():
    robot = load_robot()
    ok = True
    wrong = worked_cases(robot)
    for w in wrong:
        print("   " + w)
    print("1-2. worked and broken copies: %d wrong" % len(wrong))
    ok = ok and not wrong

    counter = random_cases(robot)
    if counter:
        print("   counterexample: %r" % (counter,))
    print("3. 300 random copies %s" % ("pass" if counter is None else "FAIL"))
    ok = ok and counter is None

    wrong = cli_cases()
    for w in wrong:
        print("   " + w)
    print("4. audit_aligned.py: %d cases wrong" % len(wrong))
    ok = ok and not wrong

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
            caught = bool(worked_cases(bugged)) or random_cases(bugged, n=40) is not None
        except Exception:
            caught = True
        print("   %-56s %s" % (name, "caught" if caught else "MISSED"))
        missed += not caught
    print("5. planted bugs: %d of %d caught" % (len(PLANTED) - missed, len(PLANTED)))
    ok = ok and not missed

    print("ALL GOOD" if ok else "FAILED")
    return 0 if ok else 1


if __name__ == "__main__":
    sys.exit(main())
