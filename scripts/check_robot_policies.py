#!/usr/bin/env python3
"""Check hitherto.robot's model of LeRobot's policies and the CLI on it.

  1. Worked cases: the indices of each of the 18 modelled policy types at
     LeRobot 0.7.1's defaults, written out here by hand from
     lerobot/policies/<type>/configuration_<type>.py; non-default configs
     (diffusion with three observation steps, pi05 with visual and
     proprioceptive memory, tdmpc's rewards, vqbet's tokens); the type
     read from the config; a rename; current_frame=False giving exactly
     LeRobot's dict; a policy that is not modelled, an unknown type and bad
     config values refused; indices given by hand.
  2. 3,000 random cases (policy, config, dataset keys, frame rate,
     latencies): every action, reward and observation offset is its index
     divided by the frame rate; every observation key is listed when
     current_frame is on; and since every modelled policy reads its
     observations at the current frame, check_delta_timestamps refuses an
     observation key exactly when its latency rounds up to a whole frame
     or more (tdmpc, which reads later observations as its model's
     targets, always), and its hint ends at minus that many frames.
  3. scripts/check_policy_config.py on configs written here: exit 1 with
     the hint for a late camera, 0 with the camera moved back or on time,
     features and fps from a dataset's meta/info.json, 2 for a policy that
     is not modelled.
  4. Planted bugs: wrong versions of hitherto/robot.py, each of which must
     fail (1) or (2).

The indices were also checked against LeRobot's own code, evaluated from
the 0.7.1 wheel, when this was written (18,090 property values, 5,400
datasets through resolve_delta_timestamps, none differ); that needs
LeRobot's source, so it is not repeated here.

Run from the repository: python3 scripts/check_robot_policies.py
"""

import contextlib
import io
import json
import math
import os
import random
import sys
import tempfile
import types

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT)
sys.path.insert(0, os.path.join(ROOT, "scripts"))

R = list  # shorthand below: R(range(...))

# LeRobot 0.7.1's defaults, by hand: (observation, image, state, action, reward).
DEFAULTS = {
    "act": (None, None, None, R(range(100)), None),
    "pi0": (None, None, None, R(range(50)), None),
    "pi0_fast": (None, None, None, R(range(50)), None),
    "pi05": (None, None, None, R(range(50)), None),
    "xvla": (None, None, None, R(range(32)), None),
    "wall_x": (None, None, None, R(range(32)), None),
    "wall_oss_05": (None, None, None, R(range(32)), None),
    "dm05": (None, None, None, R(range(50)), None),
    "eo1": (None, None, None, R(range(16)), None),
    "nat_vla": (None, None, None, R(range(32)), None),
    "molmoact2": (None, None, None, R(range(30)), None),
    "smolvla": ([0], None, None, R(range(50)), None),
    "evo1": ([0], None, None, R(range(50)), None),
    "diffusion": ([-1, 0], None, None, R(range(-1, 63)), None),
    "multi_task_dit": ([-1, 0], None, None, R(range(-1, 31)), None),
    "vqbet": ([-4, -3, -2, -1, 0], None, None, R(range(-4, 7)), None),
    "tdmpc": (R(range(6)), None, None, R(range(5)), R(range(5))),
    "g05": ([0], None, None, R(range(16)), None),
}
FIELDS = ("observation", "image", "state", "action", "reward")
POOL = ["observation.image", "observation.images.front", "observation.images.wrist", "observation.state",
        "observation.environment_state", "action", "next.reward", "next.done", "timestamp", "frame_index",
        "episode_index", "task_index"]


def load_robot(source=None):
    path = os.path.join(ROOT, "hitherto", "robot.py")
    if source is None:
        with open(path) as f:
            source = f.read()
    module = types.ModuleType("hitherto_robot_under_test")
    exec(compile(source, path, "exec"), module.__dict__)
    return module


def worked_cases(robot):
    wrong = []

    def expect(what, got, want):
        if got != want:
            wrong.append("%s: got %r, want %r" % (what, got, want))

    if set(robot.POLICY_TYPES) != set(DEFAULTS):
        wrong.append("modelled types %s, expected %s" % (sorted(robot.POLICY_TYPES), sorted(DEFAULTS)))
    for t, want in DEFAULTS.items():
        try:
            got = robot.policy_delta_indices(t)
        except Exception as problem:
            wrong.append("%s at its defaults: %s" % (t, problem))
            continue
        expect(t + " at its defaults", tuple(got[k] for k in FIELDS), want)

    got = robot.policy_delta_indices("diffusion", {"n_obs_steps": 3, "horizon": 8})
    expect("diffusion n_obs_steps 3 horizon 8", (got["observation"], got["action"]), ([-2, -1, 0], R(range(-2, 6))))
    got = robot.policy_delta_indices("vqbet", {"n_obs_steps": 2, "n_action_pred_token": 4, "action_chunk_size": 3})
    expect("vqbet 2 obs, 4 tokens of 3", (got["observation"], got["action"]), ([-1, 0], R(range(-1, 6))))
    got = robot.policy_delta_indices("tdmpc", {"horizon": 3})
    expect("tdmpc horizon 3", (got["observation"], got["action"], got["reward"]), ([0, 1, 2, 3], [0, 1, 2], [0, 1, 2]))
    got = robot.policy_delta_indices("pi05", {"use_visual_memory": True, "memory_frames": 3, "memory_stride": 10})
    expect("pi05 visual memory", (got["observation"], got["image"], got["state"]), (None, [-20, -10, 0], None))
    got = robot.policy_delta_indices("pi05", {"use_proprioceptive_memory": True, "memory_frames": 2, "memory_stride": 30})
    expect("pi05 proprioceptive memory", (got["image"], got["state"]), (None, [-30, 0]))
    got = robot.policy_delta_indices("g05", {"n_obs_steps": 3, "chunk_size": 4})
    expect("g05 3 obs", (got["observation"], got["action"]), ([-2, -1, 0], [0, 1, 2, 3]))
    expect("type read from config", robot.policy_delta_indices(None, {"type": "smolvla", "chunk_size": 2})["action"], [0, 1])

    feats = ["observation.images.front", "observation.state", "action", "timestamp"]
    d = robot.policy_delta_timestamps("pi05", 30, feats, {"use_visual_memory": True, "memory_frames": 3, "memory_stride": 15, "chunk_size": 3})
    expect("pi05 memory at 30 fps", d, {"observation.images.front": [-1.0, -0.5, 0.0], "observation.state": [0.0],
                                        "action": [0.0, 1 / 30, 2 / 30]})
    expect("act, current_frame off: only the action, as LeRobot builds it",
           robot.policy_delta_timestamps("act", 10, feats, {"chunk_size": 2}, current_frame=False), {"action": [0.0, 0.1]})
    d = robot.policy_delta_timestamps("pi05", 10, ["observation.images.cam", "action"],
                                      {"use_visual_memory": True, "memory_frames": 2, "memory_stride": 5, "chunk_size": 1},
                                      rename_map={"observation.images.cam": "observation.image"})
    expect("a renamed camera gets the image indices", d["observation.images.cam"], [-0.5, 0.0])
    d = robot.policy_delta_timestamps("smolvla", 10, ["observation.state", "action"], {"chunk_size": 1},
                                      rename_map={"observation.state": "observation.joints"})
    expect("a state renamed away from observation.state gets the observation indices", d["observation.state"], [0.0])
    d = robot.policy_delta_timestamps(None, 10, ["observation.images.front", "action"], indices={"observation": [-2, -1], "action": [0, 5]})
    expect("indices by hand", d, {"observation.images.front": [-0.2, -0.1], "action": [0.0, 0.5]})

    for t, config, needle in (("cosmos3_nano", None, "future camera frames"), ("groot", None, "model files"),
                              ("not_a_policy", None, "unknown policy type"), ("act", {"chunk_size": 0}, "chunk_size"),
                              ("act", {"chunk_size": True}, "chunk_size"), ("diffusion", {"horizon": "8"}, "horizon"),
                              ("pi05", {"use_visual_memory": 1}, "use_visual_memory")):
        try:
            robot.policy_delta_indices(t, config)
            wrong.append("%s %r was not refused" % (t, config))
        except ValueError as problem:
            if needle not in str(problem):
                wrong.append("%s %r refused without saying %r: %s" % (t, config, needle, problem))
    for bad in ({"observation": [0], "actions": [0]},):
        try:
            robot.policy_delta_timestamps(None, 10, ["action"], indices=bad)
            wrong.append("indices %r were not refused" % (bad,))
        except ValueError:
            pass
    try:
        robot.policy_delta_timestamps("act", 0, ["action"])
        wrong.append("fps 0 was not refused")
    except ValueError:
        pass
    return wrong


def random_cases(robot, n=3000, seed=0):
    rng = random.Random(seed)
    tol = 1e-4
    for case in range(n):
        t = rng.choice(sorted(DEFAULTS))
        config = {k: rng.randint(1, 12) for k in ("chunk_size", "n_obs_steps", "horizon", "n_action_pred_token",
                                                   "action_chunk_size", "memory_frames", "memory_stride")}
        config["use_visual_memory"] = rng.random() < 0.5
        config["use_proprioceptive_memory"] = rng.random() < 0.5
        feats = rng.sample(POOL, rng.randint(1, len(POOL)))
        fps = rng.choice([5, 10, 15, 24, 29.97, 30, 50, 60])
        ind = robot.policy_delta_indices(t, config)
        d = robot.policy_delta_timestamps(t, fps, feats, config)
        image = ind["image"] if ind["image"] is not None else ind["observation"]
        state = ind["state"] if ind["state"] is not None else ind["observation"]
        for key in feats:
            if key == "action":
                want = [i / fps for i in ind["action"]]
            elif key == "next.reward":
                want = [i / fps for i in ind["reward"]] if ind["reward"] is not None else None
            elif key.startswith("observation."):
                chosen = image if key.startswith("observation.image") else state if key == "observation.state" else ind["observation"]
                want = [i / fps for i in chosen] if chosen is not None else [0.0]
            else:
                want = None
            if d.get(key) != want:
                return (t, config, fps, key, d.get(key), want)
        if set(d) - set(feats):
            return (t, config, fps, "extra keys", sorted(set(d) - set(feats)))
        obs = [k for k in d if k.startswith("observation.")]
        if not obs or not d:
            continue
        latency = {k: rng.choice([0, 0.001, 0.5 / fps, 1 / fps, 1 / fps + 0.003, 2.5 / fps, 0.3]) for k in obs if rng.random() < 0.8}
        report = robot.check_delta_timestamps(d, fps, latency=latency)
        for k in obs:
            lat = latency.get(k, 0.0)
            back = math.ceil(lat * fps - tol * fps)
            r = report.keys[k]
            # Late exactly when its latest offset is after minus that many frames: for
            # every policy but tdmpc the latest is the current frame, so when back >= 1.
            if bool(r.late) != (round(max(d[k]) * fps) > -back):
                return (t, config, fps, k, lat, "late" if r.late else "not late")
            if r.late and abs(max(r.aligned) + back / fps) > 1e-9:
                return (t, config, fps, k, lat, "hint ends at %r, want %r" % (max(r.aligned), -back / fps))
    return None


def cli_cases():
    import check_policy_config as cli
    wrong = []
    with tempfile.TemporaryDirectory() as tmp:
        def run(config, *argv):
            path = os.path.join(tmp, "config.json")
            with open(path, "w") as f:
                f.write(config if isinstance(config, str) else json.dumps(config))
            out = io.StringIO()
            with contextlib.redirect_stdout(out):
                code = cli.main([path] + list(argv))
            return code, out.getvalue()

        act = {"type": "act", "chunk_size": 20,
               "input_features": {"observation.images.front": {}, "observation.state": {}},
               "output_features": {"action": {}}}
        code, text = run(act, "--fps", "10", "--latency", "observation.images.front=40ms")
        if code != 1 or "observation.images.front: [-0.1 s]" not in text or "frames +0 to +19 (20)" not in text \
                or "assumed on time (no latency given): observation.state" not in text:
            wrong.append("a late camera on act: exit %d\n%s" % (code, text))
        code, text = run(act, "--fps", "10")
        if code != 0 or "every input offset reads a frame" not in text:
            wrong.append("act with no latency: exit %d\n%s" % (code, text))
        os.makedirs(os.path.join(tmp, "ds", "meta"))
        with open(os.path.join(tmp, "ds", "meta", "info.json"), "w") as f:
            json.dump({"fps": 30, "features": {"observation.images.wrist": {}, "observation.state": {}, "action": {},
                                               "timestamp": {}, "frame_index": {}}}, f)
        code, text = run({"type": "diffusion", "n_obs_steps": 2, "horizon": 4}, "--dataset", os.path.join(tmp, "ds"),
                         "--latency", "observation.images.wrist=50ms", "--latency", "observation.state=0ms")
        if code != 1 or "at 30 fps" not in text or "observation.images.wrist: [-0.1 s, -0.066667 s]" not in text \
                or "frames -1 to +2 (4)" not in text:
            wrong.append("diffusion on a 30 fps dataset with a 50 ms wrist camera (two frames back): exit %d\n%s" % (code, text))
        code, text = run({"type": "flux3"}, "--fps", "10", "--feature", "action")
        if code != 2 or "future camera frames" not in text:
            wrong.append("a policy that is not modelled: exit %d\n%s" % (code, text))
        code, text = run("[1, 2]", "--fps", "10")
        if code != 2:
            wrong.append("a config that is not an object: exit %d\n%s" % (code, text))
        code, text = run({"chunk_size": 2}, "--type", "pi0", "--fps", "10", "--feature", "observation.state",
                         "--feature", "action", "--latency", "observation.state=0.2")
        if code != 1 or "observation.state: [-0.2 s]" not in text:
            wrong.append("--type with a latency in seconds: exit %d\n%s" % (code, text))
    return wrong


PLANTED = [
    ("diffusion's actions starting at the current frame",
     '"action": list(range(1 - n, 1 - n + h))', '"action": list(range(0, h))'),
    ("an observation key asked nothing for left out",
     "elif current_frame and name.startswith(\"observation.\"):", "elif False:"),
    ("pi05's memory without its stride",
     "memory = list(range(-(frames - 1) * stride, 1, stride))", "memory = list(range(-(frames - 1), 1))"),
    ("camera keys given the observation indices, not the image ones",
     'image = indices["image"] if indices["image"] is not None else obs', "image = obs"),
    ("vqbet's actions one token short",
     "list(range(1 - n, tokens + size - 1))", "list(range(1 - n, tokens + size - 2))"),
]


def main():
    robot = load_robot()
    ok = True
    wrong = worked_cases(robot)
    for w in wrong:
        print("   " + w)
    print("1. policy indices: %d worked cases wrong" % len(wrong))
    ok = ok and not wrong

    counter = random_cases(robot)
    if counter:
        print("   counterexample: %r" % (counter,))
    print("2. 3000 random cases %s" % ("pass" if counter is None else "FAIL"))
    ok = ok and counter is None

    wrong = cli_cases()
    for w in wrong:
        print("   " + w)
    print("3. check_policy_config.py: %d cases wrong" % len(wrong))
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
            caught = bool(worked_cases(bugged)) or random_cases(bugged, n=600) is not None
        except Exception:  # a bug that breaks the module outright is caught too
            caught = True
        print("   %-62s %s" % (name, "caught" if caught else "MISSED"))
        missed += not caught
    print("4. planted bugs: %d of %d caught" % (len(PLANTED) - missed, len(PLANTED)))
    ok = ok and not missed

    print("ALL GOOD" if ok else "FAILED")
    return 0 if ok else 1


if __name__ == "__main__":
    sys.exit(main())
