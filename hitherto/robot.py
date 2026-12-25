"""Robot data: which frames a policy can have seen when it acts.

A robot dataset stamps each frame with when it happened: the camera's
exposure, the encoder's reading. A policy running on the robot gets each of
them later, after readout, transport, decoding and inference. Training
code that pairs the action at t with the frame stamped t gives the policy
a view of the world it will never have that early. This is the lag rule of
the compiler (an input row stamped s is known at s plus its lag) applied
to the frame offsets a training loader asks for.

LeRobot describes what a training sample holds with `delta_timestamps`: for
each feature, the offsets in seconds, relative to the sample's own frame,
of the frames to load. `{"observation.images.front": [0.0], "action":
[0.0, 0.1, ...]}` pairs the current image with the next actions.

`check_delta_timestamps` reads such a dict with the latency of each input
and says which offsets read a frame that has not arrived when the policy
acts, the offsets that would not, and how far the labels look ahead (the
horizon a purged split needs). It needs nothing beyond the standard
library.

    report = hitherto.robot.check_delta_timestamps(
        {"observation.images.front": [0.0], "observation.state": [0.0],
         "action": [0.1 * i for i in range(20)]},
        fps=10,
        latency={"observation.images.front": "40ms", "observation.state": "2ms"})
    report.ok           # False
    print(report.text())
    report.aligned      # the same dict with each input moved back to frames it can have
    report.horizon_s    # 1.9: how far the labels look ahead

`policy_delta_timestamps` builds the dict LeRobot's training script builds
for one of its policies (act, diffusion, smolvla, pi0 and the rest of
POLICY_TYPES) from the policy's config and the dataset's feature keys, so
a trained policy's config.json can be checked before training.

`audit_lerobot` reads a LeRobot dataset folder and reports its timing.
`audit_aligned` checks a copy of one that was aligned for latency (each
action paired with observations recorded earlier) against its source.
"""

import bisect
import math

# Keys a loader may ask for ahead of the sample's frame: what the policy is
# trained to predict. Everything else is an input and must have arrived.
LABEL_KEYS = ("action", "next.reward", "next.done")

_UNITS = {"ns": 1e-9, "us": 1e-6, "ms": 1e-3, "s": 1.0, "min": 60.0}


class LeakyTimestamps(Exception):
    """A delta_timestamps dict that reads frames a policy cannot have."""


def _seconds(value, what):
    """A duration as seconds: a number of seconds, or text such as '40ms'."""
    if isinstance(value, bool):
        raise TypeError("%s must be a duration, not %r" % (what, value))
    if isinstance(value, (int, float)):
        if value < 0 or not math.isfinite(value):
            raise ValueError("%s must be a duration of zero or more, not %r" % (what, value))
        return float(value)
    if isinstance(value, str):
        text = value.strip()
        for unit in sorted(_UNITS, key=len, reverse=True):
            if text.endswith(unit):
                number = text[: -len(unit)].strip()
                try:
                    amount = float(number)
                except ValueError:
                    break
                if amount < 0:
                    break
                return amount * _UNITS[unit]
        raise ValueError("%s must be a duration such as '40ms', not %r" % (what, value))
    if hasattr(value, "total_seconds"):
        return float(value.total_seconds())
    raise TypeError("%s must be a duration such as '40ms', not %r" % (what, value))


def _frames_text(n, fps):
    return "%d frame%s at %g fps" % (n, "" if n == 1 else "s", fps)


def _ms(seconds):
    value = seconds * 1000.0
    return ("%.3f" % value).rstrip("0").rstrip(".") + " ms"


def _s(seconds):
    return ("%.6f" % seconds).rstrip("0").rstrip(".") + " s"


class KeyReport:
    """What one key of delta_timestamps reads.

    role        "input" or "label"
    offsets     the offsets asked for, in seconds
    latency_s   the delay before the input reaches the policy (inputs only)
    declared    whether that latency was given or assumed to be zero
    latest_ok_s the latest offset the policy can have: minus the latency,
                rounded down to a whole frame (inputs only)
    late        the offsets later than that (inputs only)
    off_grid    the offsets that are not a whole number of frames
    aligned     the offsets moved back by the fewest whole frames that make
                every one of them available (inputs), or unchanged (labels)
    """

    def __init__(self, key, role, offsets, latency_s, declared, latest_ok_s, late, off_grid, aligned):
        self.key = key
        self.role = role
        self.offsets = offsets
        self.latency_s = latency_s
        self.declared = declared
        self.latest_ok_s = latest_ok_s
        self.late = late
        self.off_grid = off_grid
        self.aligned = aligned

    @property
    def ok(self):
        return not self.late and not self.off_grid


class TimestampReport:
    """The result of check_delta_timestamps.

    ok          True when every input offset reads a frame the policy has
    keys        {key: KeyReport}
    aligned     the delta_timestamps with every input moved back as far as
                it needs, labels as they were
    horizon_s   the furthest any label looks ahead, in seconds (0 if none
                looks ahead): the horizon to purge for (hitherto.PurgedSplit)
    lookback_s  the furthest any key reads back, in seconds
    assumed     input keys whose latency was not given and was taken as zero
    first_usable_frame
                the first frame of an episode at which every input's latest
                arrived frame lies inside the episode. LeRobot clamps a frame
                index before the episode's first frame to the first frame, so
                a sample earlier than this reads frame 0 before it has arrived.
                0 when every input is on time. See usable_indices.
    """

    def __init__(self, fps, keys):
        self.fps = fps
        self.keys = keys
        self.aligned = {k: list(r.aligned) for k, r in keys.items()}
        label_offsets = [o for r in keys.values() if r.role == "label" for o in r.offsets]
        all_offsets = [o for r in keys.values() for o in r.offsets]
        self.horizon_s = max([0.0] + label_offsets)
        self.lookback_s = max([0.0] + [-o for o in all_offsets])
        self.assumed = sorted(k for k, r in keys.items() if r.role == "input" and not r.declared)
        self.first_usable_frame = max([round(-r.latest_ok_s * fps) for r in keys.values()
                                       if r.role == "input"] + [0])

    @property
    def ok(self):
        return all(r.ok for r in self.keys.values())

    def text(self):
        """The report as the command line prints it."""
        lines = []
        for key in sorted(self.keys):
            r = self.keys[key]
            if r.off_grid:
                lines.append("%s: offsets not on a frame at %g fps" % (key, self.fps))
                lines.append("  offsets : %s" % ", ".join(_s(o) for o in r.off_grid))
                lines.append("  hint    : use whole multiples of %s" % _s(1.0 / self.fps))
            if r.late:
                lines.append("%s reads frames the policy does not have yet" % key)
                lines.append("  found   : offset%s %s, but this input arrives %s after it is stamped"
                             % ("" if len(r.late) == 1 else "s", ", ".join(_s(o) for o in r.late),
                                _ms(r.latency_s)))
                need = round(-r.latest_ok_s * self.fps)
                lines.append("  rule    : an input's offset must be %s or earlier (%s %s %s)"
                             % (_s(r.latest_ok_s), _frames_text(need, self.fps),
                                "covers" if need == 1 else "cover", _ms(r.latency_s)))
                lines.append("  hint    : %s: %s" % (key, "[" + ", ".join(_s(o) for o in r.aligned) + "]"))
        if not lines:
            lines.append("every input offset reads a frame the policy has when it acts")
        if self.assumed:
            lines.append("assumed on time (no latency given): %s" % ", ".join(self.assumed))
        lines.append("labels look ahead %s; inputs and labels read back %s"
                     % (_s(self.horizon_s), _s(self.lookback_s)))
        return "\n".join(lines) + "\n"

    def raise_if_leaky(self):
        if not self.ok:
            raise LeakyTimestamps(self.text())
        return self


def check_delta_timestamps(delta_timestamps, fps, latency=None, labels=LABEL_KEYS, tolerance_s=1e-4):
    """Check a LeRobot-style delta_timestamps dict against the latency of
    each input. See the module's docstring. `latency` maps a key to a
    duration (seconds, or text such as '40ms'); keys not in it are taken as
    on time and listed in `assumed`. `labels` are the keys the policy is
    trained to predict, which may read ahead. Returns a TimestampReport;
    call raise_if_leaky() on it to turn a leak into an exception."""
    if not isinstance(delta_timestamps, dict) or not delta_timestamps:
        raise TypeError("delta_timestamps must be a non-empty dict from feature key to a list of offsets")
    fps = float(fps)
    if not (fps > 0 and math.isfinite(fps)):
        raise ValueError("fps must be a positive number, not %r" % (fps,))
    if isinstance(latency, (int, float)) and not isinstance(latency, bool):
        raise TypeError("latency must be a dict from feature key to a duration, not %r. LeRobot's own "
                        "check_delta_timestamps takes tolerance_s third; here pass it as tolerance_s=" % (latency,))
    latency = dict(latency or {})
    unknown = sorted(set(latency) - set(delta_timestamps))
    if unknown:
        raise ValueError("latency is given for keys that delta_timestamps does not ask for: %s" % ", ".join(unknown))
    frame = 1.0 / fps
    keys = {}
    for key, offsets in delta_timestamps.items():
        offsets = [float(o) for o in offsets]
        if not offsets:
            raise ValueError("delta_timestamps[%r] is empty" % key)
        off_grid = [o for o in offsets if abs(o * fps - round(o * fps)) * frame > tolerance_s]
        if key in labels:
            keys[key] = KeyReport(key, "label", offsets, None, key in latency, None, [], off_grid, offsets)
            continue
        declared = key in latency
        lat = _seconds(latency[key], "latency[%r]" % key) if declared else 0.0
        # The latest frame whose data has arrived: minus the latency, rounded
        # down to a whole frame. A frame exactly at the boundary has arrived.
        frames_back = math.ceil(lat * fps - tolerance_s * fps)
        latest_ok = -frames_back * frame
        late = [o for o in offsets if o > latest_ok + tolerance_s]
        shift = 0.0
        if late:
            shift = math.ceil((max(offsets) - latest_ok) * fps - tolerance_s * fps) * frame
        aligned = [round((o - shift) * fps) / fps for o in offsets]
        keys[key] = KeyReport(key, "input", offsets, lat, declared, latest_ok, late, off_grid, aligned)
    return TimestampReport(fps, keys)


def act_delta_timestamps(fps, input_keys, chunk_size, n_obs_steps=1, action_key="action"):
    """The delta_timestamps LeRobot builds for ACT-style policies: each
    input at the current frame (and n_obs_steps - 1 before it), and
    chunk_size actions from the current frame on."""
    fps = float(fps)
    if not (fps > 0 and math.isfinite(fps)):
        raise ValueError("fps must be a positive number, not %r" % (fps,))
    for name, value in (("chunk_size", chunk_size), ("n_obs_steps", n_obs_steps)):
        if isinstance(value, bool) or not hasattr(value, "__index__") or value < 1:
            raise ValueError("%s must be a whole number of 1 or more, not %r" % (name, value))
    frame = 1.0 / fps
    obs = [round(-(n_obs_steps - 1 - i) * frame, 9) for i in range(n_obs_steps)]
    out = {key: list(obs) for key in input_keys}
    out[action_key] = [round(i * frame, 9) for i in range(chunk_size)]
    return out



# The frame indices each of LeRobot's policies asks its training loader for,
# from the observation_delta_indices, action_delta_indices and
# reward_delta_indices properties (and, for pi05, the image_ and
# state_observation_delta_indices ones) of each config class in lerobot
# 0.7.1, lerobot/policies/<type>/configuration_<type>.py. The defaults are
# the dataclass defaults there. None means the policy asks for nothing, and
# the loader then gives an observation key the sample's own frame.
LEROBOT_VERSION = "0.7.1"

# Policies that read future camera frames or states as prediction targets
# (world models and the like), or whose indices depend on a model file.
# Their future observations are labels, which the input check cannot tell
# apart from a leak, so they are not modelled here: pass the indices to
# policy_delta_timestamps yourself and choose the labels.
_NOT_MODELLED = {
    "cosmos3_nano": "reads future camera frames as prediction targets",
    "cosmos3_edge": "reads future camera frames as prediction targets",
    "fastwam": "reads future video frames as prediction targets",
    "flux3": "reads future camera frames as prediction targets",
    "lawam": "reads future video frames as prediction targets",
    "lingbot_va": "reads future video frames as prediction targets",
    "lingbot_vla_v2": "reads a future camera frame when align_params is set",
    "longwam": "reads future video frames as prediction targets",
    "praxis": "reads a window of future observations",
    "vla_jepa": "reads future video frames when its world model is on",
    "groot": "takes its action horizon from the model files",
    "fineart_vla": "has no delta indices of its own in lerobot 0.7.1",
    "gaussian_actor": "is an online RL actor with no delta indices",
}


def _whole(config, name, default):
    value = config.get(name, default)
    if isinstance(value, bool) or not hasattr(value, "__index__") or value < 1:
        raise ValueError("config[%r] must be a whole number of 1 or more, not %r" % (name, value))
    return int(value)


def _flag(config, name):
    value = config.get(name, False)
    if not isinstance(value, bool):
        raise ValueError("config[%r] must be true or false, not %r" % (name, value))
    return value


def _chunk(default):
    # observation None, action range(chunk_size): act, pi0, pi0_fast, xvla,
    # wall_x, wall_oss_05, dm05, eo1, nat_vla, molmoact2.
    return lambda c: {"action": list(range(_whole(c, "chunk_size", default)))}


def _current_and_chunk(default):
    # observation [0], action range(chunk_size): smolvla, evo1.
    return lambda c: {"observation": [0], "action": list(range(_whole(c, "chunk_size", default)))}


def _history_and_horizon(n_obs, horizon):
    # diffusion, multi_task_dit: observation range(1 - n_obs_steps, 1),
    # action range(1 - n_obs_steps, 1 - n_obs_steps + horizon).
    def f(c):
        n, h = _whole(c, "n_obs_steps", n_obs), _whole(c, "horizon", horizon)
        return {"observation": list(range(1 - n, 1)), "action": list(range(1 - n, 1 - n + h))}
    return f


def _vqbet(c):
    n = _whole(c, "n_obs_steps", 5)
    tokens, size = _whole(c, "n_action_pred_token", 3), _whole(c, "action_chunk_size", 5)
    return {"observation": list(range(1 - n, 1)), "action": list(range(1 - n, tokens + size - 1))}


def _tdmpc(c):
    # Observations 0..horizon: the later ones are the targets of its latent
    # dynamics model, which the check reports as reading ahead.
    h = _whole(c, "horizon", 5)
    return {"observation": list(range(h + 1)), "action": list(range(h)), "reward": list(range(h))}


def _g05(c):
    n = _whole(c, "n_obs_steps", 1)
    return {"observation": list(range(-(n - 1), 1)), "action": list(range(_whole(c, "chunk_size", 16)))}


def _pi05(c):
    out = {"action": list(range(_whole(c, "chunk_size", 50)))}
    frames, stride = _whole(c, "memory_frames", 6), _whole(c, "memory_stride", 30)
    memory = list(range(-(frames - 1) * stride, 1, stride))
    if _flag(c, "use_visual_memory"):
        out["image"] = list(memory)
    if _flag(c, "use_proprioceptive_memory"):
        out["state"] = list(memory)
    return out


_POLICIES = {
    "act": _chunk(100), "pi0": _chunk(50), "pi0_fast": _chunk(50), "xvla": _chunk(32),
    "wall_x": _chunk(32), "wall_oss_05": _chunk(32), "dm05": _chunk(50), "eo1": _chunk(16),
    "nat_vla": _chunk(32), "molmoact2": _chunk(30),
    "smolvla": _current_and_chunk(50), "evo1": _current_and_chunk(50),
    "diffusion": _history_and_horizon(2, 64), "multi_task_dit": _history_and_horizon(2, 32),
    "vqbet": _vqbet, "tdmpc": _tdmpc, "g05": _g05, "pi05": _pi05,
}
POLICY_TYPES = tuple(sorted(_POLICIES))


def policy_delta_indices(policy_type=None, config=None):
    """The frame indices LeRobot's policy of type `policy_type` asks the
    loader for, given its config (a dict such as a trained policy's
    config.json; missing fields take LeRobot's defaults). If policy_type is
    None it is read from config["type"]. Returns a dict with keys
    observation, image, state, action and reward, each a list of whole
    frame offsets or None (image and state override observation for camera
    and state keys, as pi05's memory does)."""
    config = dict(config or {})
    if policy_type is None:
        policy_type = config.get("type")
    if policy_type in _NOT_MODELLED:
        raise ValueError("policy type %r %s; pass its indices to policy_delta_timestamps yourself"
                         % (policy_type, _NOT_MODELLED[policy_type]))
    if policy_type not in _POLICIES:
        raise ValueError("unknown policy type %r; modelled: %s" % (policy_type, ", ".join(POLICY_TYPES)))
    out = dict.fromkeys(("observation", "image", "state", "action", "reward"))
    out.update(_POLICIES[policy_type](config))
    return out


def policy_delta_timestamps(policy_type, fps, features, config=None, rename_map=None,
                            current_frame=True, indices=None):
    """The delta_timestamps LeRobot builds for a policy on a dataset with
    these feature keys (lerobot/datasets/factory.py, resolve_delta_timestamps):
    reward and action keys get the reward and action indices, camera keys
    (observation.image...) the image indices, observation.state the state
    indices, and any other observation.* key the observation indices, each
    divided by fps. rename_map maps a dataset key to the policy's name for it.

    With current_frame (the default), an observation key the policy asks
    nothing for is listed at [0.0]: the loader gives it the sample's own
    frame, and check_delta_timestamps can only judge offsets it is shown.
    Pass current_frame=False for exactly the dict LeRobot builds.

    `indices` is a dict as policy_delta_indices returns, for a policy that
    is not modelled; policy_type and config are then not read."""
    fps = float(fps)
    if not (fps > 0 and math.isfinite(fps)):
        raise ValueError("fps must be a positive number, not %r" % (fps,))
    if indices is None:
        indices = policy_delta_indices(policy_type, config)
    else:
        unknown = sorted(set(indices) - {"observation", "image", "state", "action", "reward"})
        if unknown:
            raise ValueError("indices has keys LeRobot does not use: %s" % ", ".join(unknown))
        indices = dict(dict.fromkeys(("observation", "image", "state", "action", "reward")), **indices)
    obs = indices["observation"]
    image = indices["image"] if indices["image"] is not None else obs
    state = indices["state"] if indices["state"] is not None else obs
    out = {}
    for key in features:
        name = (rename_map or {}).get(key, key)
        if name == "next.reward" and indices["reward"] is not None:
            out[key] = [i / fps for i in indices["reward"]]
        if name == "action" and indices["action"] is not None:
            out[key] = [i / fps for i in indices["action"]]
        if name.startswith("observation.image"):
            chosen = image
        elif name == "observation.state":
            chosen = state
        else:
            chosen = obs if name.startswith("observation.") else None
        if chosen is not None:
            out[key] = [i / fps for i in chosen]
        elif current_frame and name.startswith("observation."):
            out[key] = [0.0]
    return out

def usable_indices(episode_lengths, first_usable_frame):
    """The positions of the samples a policy can be trained on without an
    episode start leaking: every frame of every episode except the first
    `first_usable_frame` (TimestampReport.first_usable_frame).

    `episode_lengths` are the frame counts of the episodes in the order the
    dataset holds them; the positions count from 0 across all of them, as a
    LeRobotDataset loaded with every episode numbers its samples. Pass the
    result to torch.utils.data.Subset, or to a sampler, to skip the samples
    whose input LeRobot would clamp onto a frame that has not arrived."""
    first = first_usable_frame
    if isinstance(first, bool) or not hasattr(first, "__index__") or first < 0:
        raise ValueError("first_usable_frame must be a whole number of 0 or more, not %r" % (first,))
    out, start = [], 0
    for n in episode_lengths:
        if isinstance(n, bool) or not hasattr(n, "__index__") or n < 0:
            raise ValueError("episode lengths must be whole numbers of 0 or more, not %r" % (n,))
        out.extend(range(start + min(int(first), int(n)), start + int(n)))
        start += int(n)
    return out


class LatencyReport:
    """The result of latency_from_ages.

    quantile    the share of frames the declared latency covers
    latency_s   the latency to declare, in seconds: the smallest measured age
                at or below which at least `quantile` of the frames lie
    count       how many ages were measured (missing ones are not counted)
    exceed      how many of them are later than latency_s. At a frame rate
                fewer are read too early, because the input moves back by
                whole frames: see early_at
    ages        the measured ages, in seconds, smallest first
    median_s, worst_s
                the median and the largest age, in seconds
    """

    def __init__(self, **fields):
        self.__dict__.update(fields)

    def frames(self, fps):
        """Whole frames back an input with this latency is read at `fps`."""
        fps = float(fps)
        if not (fps > 0 and math.isfinite(fps)):
            raise ValueError("fps must be a positive number, not %r" % (fps,))
        return math.ceil(self.latency_s * fps - 1e-4 * fps)

    def early_at(self, fps):
        """How many frames a policy trained at `fps` with this latency is
        given before they arrived: those older than frames(fps) whole frames."""
        return self.count - bisect.bisect_right(self.ages, self.frames(fps) / float(fps) + 1e-4)

    def text(self):
        within = self.count - self.exceed
        return ("declare %s: %d of %d frames (%.2f%%) arrive within it, %d later; median %s, worst %s\n"
                % (_ms(self.latency_s), within, self.count, 100.0 * within / self.count, self.exceed,
                   _ms(self.median_s), _ms(self.worst_s)))


def latency_from_ages(ages, quantile=0.99):
    """The latency to declare for an input from how old its data was when
    it was used, measured frame by frame (seconds; NaN for frames with
    nothing measured). A declared latency is one number while the measured
    age varies, so this takes the smallest age that covers `quantile` of
    the frames and says how many it does not cover. Rounding the other way
    would declare a latency some frames are later than without saying so."""
    if isinstance(quantile, bool) or not isinstance(quantile, (int, float)) or not 0 < quantile <= 1:
        raise ValueError("quantile must be a number above 0 and at most 1, not %r" % (quantile,))
    values = []
    for a in ages:
        a = float(a)
        if math.isnan(a):
            continue
        if a < 0 or math.isinf(a):
            raise ValueError("an age must be a finite number of seconds, 0 or more, not %r" % (a,))
        values.append(a)
    if not values:
        raise ValueError("no ages were measured")
    values.sort()
    n = len(values)
    latency = values[max(math.ceil(quantile * n - 1e-9), 1) - 1]
    exceed = n - bisect.bisect_right(values, latency)
    median = values[(n - 1) // 2] if n % 2 else 0.5 * (values[n // 2 - 1] + values[n // 2])
    return LatencyReport(quantile=float(quantile), latency_s=latency, count=n, exceed=exceed,
                         median_s=median, worst_s=values[-1], ages=values)


# ------------------------------------------------------------- dataset audit


class AuditReport:
    """What audit_lerobot found in one dataset.

    path, fps, codebase_version
    episodes, frames        counts read from the data files
    input_keys, label_keys  features split as check_delta_timestamps splits them
    other_keys              features that are neither (not observation.*, not
                            a label), which nothing here checks
    clock_error_s           the largest gap between a frame's `timestamp` and
                            frame_index / fps, over every frame
    synthetic_clock         True when that gap is within the tolerance: the
                            timestamps say where a frame sits in the episode,
                            not when anything was captured or arrived, so the
                            dataset alone cannot show its latency
    uneven_steps            frames whose step from the previous frame of the
                            same episode is not one frame (dropped or
                            repeated frames)
    loader                  the check of ACT's loader for this dataset with
                            the given latency (a TimestampReport), or None
    first_usable_frame      with a loader: the first frame of an episode at
                            which every input's aligned offset lands inside the
                            episode. LeRobot clamps an index before the first
                            frame to the first frame (and sets <key>_is_pad),
                            so a sample earlier than this is given a frame the
                            policy would not have had yet
    start_leaks             with a loader: how many samples that is, over all
                            episodes, unless the training code drops samples
                            whose input is padding
    episode_lengths         frames per episode, in episode order; with
                            first_usable_frame, usable_indices gives the
                            samples to train on
    """

    def __init__(self, **fields):
        self.__dict__.update(fields)

    def text(self):
        lines = [
            "%s: %d episodes, %d frames at %g fps (LeRobot %s)"
            % (self.path, self.episodes, self.frames, self.fps, self.codebase_version),
            "inputs : %s" % (", ".join(self.input_keys) or "none"),
            "labels : %s" % (", ".join(self.label_keys) or "none"),
        ]
        if self.other_keys:
            lines.append("other  : %s (neither an input nor a label; not checked)" % ", ".join(self.other_keys))
        if self.synthetic_clock:
            lines.append("clock  : every timestamp is frame_index / fps (largest gap %.1e s). The dataset records where"
                         " a frame sits in its episode, not when it was captured or reached the policy, so its latency"
                         " has to be measured elsewhere and declared." % self.clock_error_s)
        else:
            lines.append("clock  : timestamps differ from frame_index / fps by up to %s: they carry real timing"
                         % _ms(self.clock_error_s))
        lines.append("steps  : %d frames are not one frame after the frame before them in their episode"
                     % self.uneven_steps)
        if self.loader is not None:
            lines.append("ACT loader with the declared latency:")
            lines.extend("  " + line for line in self.loader.text().rstrip("\n").split("\n"))
            if self.first_usable_frame:
                lines.append("usable : %d of %d samples, skipping the first %d frame%s of each episode"
                             " (hitherto.robot.usable_indices)"
                             % (self.frames - self.start_leaks, self.frames, self.first_usable_frame,
                                "" if self.first_usable_frame == 1 else "s"))
            if self.start_leaks:
                lines.append("starts : with the aligned offsets, %d of %d samples (%.1f%%) sit within %d frame%s of their"
                             " episode's start. LeRobot clamps their input to the first frame and sets <key>_is_pad, so"
                             " they are given a frame that has not arrived. Drop samples whose input is padding, or"
                             " sample from frame %d of each episode."
                             % (self.start_leaks, self.frames, 100.0 * self.start_leaks / max(self.frames, 1),
                                self.first_usable_frame, "" if self.first_usable_frame == 1 else "s",
                                self.first_usable_frame))
        return "\n".join(lines) + "\n"


def audit_lerobot(path, latency=None, chunk_size=None, labels=LABEL_KEYS, tolerance_s=1e-4):
    """Read a LeRobot dataset folder (meta/info.json and the parquet files
    under data/) and report its timing. Nothing in the folder is changed.
    With `latency` (as for check_delta_timestamps) and `chunk_size`, also
    checks the loader ACT would build for it: each input at the current
    frame and chunk_size actions from it. Needs pandas and pyarrow."""
    import glob
    import json
    import os

    import numpy as np
    import pandas as pd

    with open(os.path.join(path, "meta", "info.json")) as f:
        info = json.load(f)
    fps = float(info["fps"])
    features = info.get("features", {})
    bookkeeping = {"timestamp", "frame_index", "episode_index", "index", "task_index"}
    keys = [k for k in features if k not in bookkeeping]
    label_keys = [k for k in keys if k in labels]
    input_keys = [k for k in keys if k.startswith("observation.")]
    other_keys = [k for k in keys if k not in label_keys and k not in input_keys]
    files = sorted(glob.glob(os.path.join(path, "data", "**", "*.parquet"), recursive=True))
    if not files:
        raise ValueError("no parquet files under %s" % os.path.join(path, "data"))
    df = pd.concat([pd.read_parquet(f, columns=["episode_index", "frame_index", "timestamp"]) for f in files],
                   ignore_index=True).sort_values(["episode_index", "frame_index"], kind="stable")
    ts = df["timestamp"].to_numpy(dtype="float64")
    fi = df["frame_index"].to_numpy(dtype="int64")
    ep = df["episode_index"].to_numpy(dtype="int64")
    clock_error = float(np.max(np.abs(ts - fi / fps))) if len(df) else 0.0
    same_episode = ep[1:] == ep[:-1]
    steps = np.diff(ts)[same_episode]
    uneven = int(np.sum(np.abs(steps - 1.0 / fps) > tolerance_s))
    loader = None
    if latency is not None or chunk_size is not None:
        if chunk_size is None:
            raise ValueError("give chunk_size with latency to check ACT's loader")
        unknown = sorted(set(latency or {}) - set(input_keys))
        if unknown:
            raise ValueError("latency is given for keys that are not inputs of this dataset: %s" % ", ".join(unknown))
        delta = act_delta_timestamps(fps, input_keys, chunk_size)
        loader = check_delta_timestamps(delta, fps, latency=latency, labels=labels, tolerance_s=tolerance_s)
    lengths = [int(n) for n in df.groupby("episode_index", sort=True).size()]
    first_usable = start_leaks = 0
    if loader is not None:
        # A sample closer to its episode's start than its inputs' latest arrived frame has
        # that frame clamped to frame 0, which has not arrived yet.
        first_usable = loader.first_usable_frame
        start_leaks = int(sum(min(n, first_usable) for n in lengths))
    return AuditReport(
        path=path, fps=fps, codebase_version=info.get("codebase_version", "?"),
        episodes=int(df["episode_index"].nunique()), frames=int(len(df)),
        input_keys=input_keys, label_keys=label_keys, other_keys=other_keys, clock_error_s=clock_error,
        synthetic_clock=clock_error <= tolerance_s, uneven_steps=uneven, loader=loader,
        first_usable_frame=first_usable, start_leaks=start_leaks, episode_lengths=lengths,
    )


# ------------------------------------------------------- aligned copy audit

# Bookkeeping columns an aligned copy renumbers; they are checked, not traced.
_RENUMBERED = ("index", "frame_index", "episode_index", "task_index", "timestamp")
_STATS_CHECKED = ("min", "max", "mean", "std", "count")


def _is_label(key, labels):
    return key in labels or key.startswith("next.") or key.startswith("complementary_info.")


class AlignedReport:
    """What audit_aligned found.

    fps, episodes, source_frames, aligned_frames
    shifts      {column: frames} how far ahead in the source each column of
                the aligned copy reads: aligned frame k of an episode holds
                source frame k + shifts[column] of the same episode. A video
                key's shift comes from its decode time (the timestamp column
                and the episode's from_timestamp). None when the column
                matches at no single shift across episodes.
    constant    columns whose values do not tell their shift (equal at more
                than one shift in every episode)
    separation  {input: frames} how many frames older than the action each
                input is in the aligned copy: shifts[action] - shifts[input]
    needed      {input: frames} the whole frames its declared latency needs
                (0 when no latency is given)
    late        inputs whose separation is less than needed
    assumed     inputs with no latency given, taken as on time
    problems    metadata the copy gets wrong, one line each
    notes       things worth knowing that are not wrong
    """

    def __init__(self, **fields):
        self.__dict__.update(fields)

    @property
    def ok(self):
        return not self.late and not self.problems and None not in self.shifts.values()

    def text(self):
        lines = ["aligned copy: %d episodes, %d of the source's %d frames kept, at %g fps"
                 % (self.episodes, self.aligned_frames, self.source_frames, self.fps)]
        for key in sorted(self.shifts):
            shift = self.shifts[key]
            lines.append("  %-38s %s" % (key, "matches the source at no single shift" if shift is None
                                         else "source frame k%+d" % shift if shift else "source frame k"))
        for key in sorted(self.constant):
            lines.append("  %-38s constant, so its shift cannot be seen" % key)
        for key in sorted(self.separation):
            sep, need = self.separation[key], self.needed.get(key, 0)
            state = "covers" if sep >= need else "LATE"
            lines.append("input %s is %d frame%s older than the action; its latency needs %d: %s"
                         % (key, sep, "" if sep == 1 else "s", need, state))
        if self.assumed:
            lines.append("assumed on time (no latency given): " + ", ".join(self.assumed))
        for p in self.problems:
            lines.append("problem: " + p)
        for n in self.notes:
            lines.append("note   : " + n)
        lines.append("OK" if self.ok else "NOT OK")
        return "\n".join(lines) + "\n"


def _read_dataset(path):
    import glob
    import json
    import os

    import pandas as pd

    with open(os.path.join(path, "meta", "info.json")) as f:
        info = json.load(f)
    stats_path = os.path.join(path, "meta", "stats.json")
    stats = None
    if os.path.exists(stats_path):
        with open(stats_path) as f:
            stats = json.load(f)
    data = sorted(glob.glob(os.path.join(path, "data", "**", "*.parquet"), recursive=True))
    eps = sorted(glob.glob(os.path.join(path, "meta", "episodes", "**", "*.parquet"), recursive=True))
    if not data or not eps:
        raise ValueError("%s: no data or no meta/episodes parquet files" % path)
    frames = pd.concat([pd.read_parquet(f) for f in data], ignore_index=True)
    episodes = pd.concat([pd.read_parquet(f) for f in eps], ignore_index=True)
    if "index" in frames:
        frames = frames.sort_values("index", kind="stable").reset_index(drop=True)
    episodes = episodes.sort_values("episode_index", kind="stable").reset_index(drop=True)
    return info, stats, frames, episodes


def _column_array(series):
    import numpy as np

    values = series.to_numpy()
    if len(values) and isinstance(values[0], (list, tuple, np.ndarray)):
        return np.stack([np.asarray(v) for v in values])
    return np.asarray(values)


def _matching_shifts(src, dst):
    """Every s with dst[k] == src[k + s] for all k (exact, element by element)."""
    import numpy as np

    n, m = len(src), len(dst)
    out = []
    for s in range(n - m + 1):
        piece = src[s:s + m]
        if piece.shape == dst.shape and np.array_equal(piece, dst):
            out.append(s)
    return out


def _stats_of(array):
    import numpy as np

    a = array.astype(np.float64)
    if a.ndim == 1:
        a = a[:, None]
    return {"min": a.min(axis=0), "max": a.max(axis=0), "mean": a.mean(axis=0),
            "std": a.std(axis=0), "count": np.array([len(a)])}


def _stats_differ(stored, computed, rtol=1e-5, atol=1e-6):
    import numpy as np

    for name in _STATS_CHECKED:
        if name not in stored:
            continue
        want = np.asarray(stored[name], dtype=np.float64).ravel()
        got = np.asarray(computed[name], dtype=np.float64).ravel()
        if want.shape != got.shape or not np.allclose(want, got, rtol=rtol, atol=atol):
            return name
    return None


def audit_aligned(src, aligned, latency=None, labels=LABEL_KEYS, tolerance_s=1e-4):
    """Check a copy of a LeRobot v3 dataset that was aligned for latency
    against its source, read only.

    An aligned copy pairs each action with observations recorded earlier:
    aligned frame k of an episode keeps the source's observations of some
    frame and the action of a later one, and each episode loses its last
    frames. This reads both folders (meta/info.json, meta/stats.json, the
    meta/episodes and data parquet files) and, per episode, finds how far
    each column was moved by matching its values exactly against the source.
    A video key is not decoded: it is decoded at the row's timestamp plus the
    episode's from_timestamp, so its shift is read from those. It then says,
    for each input (an observation.* key), how many frames older than the
    action it is, against the whole frames its latency in `latency` needs at
    the dataset's frame rate (as check_delta_timestamps rounds them), and
    checks the copy's bookkeeping: the same episodes, frame_index 0..L-1,
    index 0..N-1 in order, episode lengths and dataset_from/to_index,
    info.json's totals, timestamps on the frame grid, decode times inside
    each episode's video range, and stats.json and the per-episode stats of
    every non-video feature against the rows (min, max, mean, std, count).

    Labels are `labels` and every next.* and complementary_info.* key; they
    must all move together. Returns an AlignedReport."""
    import numpy as np

    info_s, _, src_frames, src_eps = _read_dataset(src)
    info_a, stats_a, frames, eps = _read_dataset(aligned)
    fps = float(info_a.get("fps") or 0)
    if fps <= 0 or float(info_s.get("fps") or 0) != fps:
        raise ValueError("the two datasets must have the same positive fps, not %r and %r"
                         % (info_s.get("fps"), info_a.get("fps")))
    features = info_a.get("features", {})
    videos = [k for k, f in features.items() if f.get("dtype") == "video"]
    images = [k for k, f in features.items() if f.get("dtype") in ("image", "video")]
    traced = [c for c in frames.columns if c not in _RENUMBERED and c not in images]
    latency = {} if latency is None else dict(latency)
    unknown = sorted(set(latency) - {k for k in features if k.startswith("observation.")})
    if unknown:
        raise ValueError("latency is given for keys that are not inputs of the dataset: %s" % ", ".join(unknown))
    problems, notes = [], []

    src_by_ep = dict(tuple(src_frames.groupby("episode_index", sort=True)))
    dst_by_ep = dict(tuple(frames.groupby("episode_index", sort=True)))
    if sorted(src_by_ep) != sorted(dst_by_ep):
        problems.append("the copy has episodes %s, the source %s"
                        % (_range_text(sorted(dst_by_ep)), _range_text(sorted(src_by_ep))))
    common = [e for e in sorted(dst_by_ep) if e in src_by_ep]

    candidates = {c: None for c in traced + videos}
    src_eps_by = src_eps.set_index("episode_index")
    dst_eps_by = eps.set_index("episode_index")
    for e in common:
        s_ep = src_by_ep[e].sort_values("frame_index")
        d_ep = dst_by_ep[e].sort_values("frame_index")
        T, L = len(s_ep), len(d_ep)
        if L > T:
            problems.append("episode %d has %d frames, more than the source's %d" % (e, L, T))
            continue
        for c in traced:
            if c not in s_ep:
                problems.append("column %s is not in the source" % c)
                candidates[c] = set()
                continue
            found = set(_matching_shifts(_column_array(s_ep[c]), _column_array(d_ep[c])))
            candidates[c] = found if candidates[c] is None else candidates[c] & found
        for v in videos:
            col = "videos/%s/from_timestamp" % v
            if col not in dst_eps_by or col not in src_eps_by:
                problems.append("meta/episodes has no %s" % col)
                candidates[v] = set()
                continue
            t_src = src_eps_by.at[e, col] + s_ep["timestamp"].to_numpy(dtype=np.float64)
            t_dst = dst_eps_by.at[e, col] + d_ep["timestamp"].to_numpy(dtype=np.float64)
            found = {s for s in range(T - L + 1) if np.allclose(t_src[s:s + L], t_dst, atol=tolerance_s)}
            candidates[v] = found if candidates[v] is None else candidates[v] & found
            end = dst_eps_by.at[e, "videos/%s/to_timestamp" % v]
            if len(t_dst) and t_dst[-1] > end + tolerance_s:
                problems.append("episode %d decodes %s at %.4f s, after its video range ends at %.4f s"
                                % (e, v, t_dst[-1], end))

    shifts, constant = {}, []
    for c, found in candidates.items():
        if found is None:
            continue
        if len(found) == 1:
            shifts[c] = next(iter(found))
        elif not found:
            shifts[c] = None
        else:
            constant.append(c)

    label_cols = [c for c in shifts if _is_label(c, labels)]
    label_shifts = {shifts[c] for c in label_cols if shifts[c] is not None}
    if len(label_shifts) > 1:
        problems.append("the labels moved by different amounts: %s"
                        % ", ".join("%s %+d" % (c, shifts[c]) for c in sorted(label_cols)))
    action = "action" if "action" in shifts else (sorted(label_cols)[0] if label_cols else None)
    separation, needed, late, assumed = {}, {}, [], []
    for c in sorted(shifts):
        if not c.startswith("observation.") or shifts[c] is None or action is None or shifts[action] is None:
            continue
        separation[c] = shifts[action] - shifts[c]
        lat = _seconds(latency[c], "latency[%r]" % c) if c in latency else 0.0
        if c not in latency:
            assumed.append(c)
        needed[c] = max(0, math.ceil(lat * fps - tolerance_s * fps))
        if separation[c] < needed[c]:
            late.append(c)

    # Bookkeeping of the copy.
    n = len(frames)
    if "index" in frames and not np.array_equal(frames["index"].to_numpy(), np.arange(n)):
        problems.append("index is not 0..%d in order" % (n - 1))
    start = 0
    for e in sorted(dst_by_ep):
        d_ep = dst_by_ep[e]
        L = len(d_ep)
        fi = np.sort(d_ep["frame_index"].to_numpy())
        if not np.array_equal(fi, np.arange(L)):
            problems.append("episode %d: frame_index is not 0..%d" % (e, L - 1))
        ts = d_ep.sort_values("frame_index")["timestamp"].to_numpy(dtype=np.float64)
        if L and np.abs(ts - np.arange(L) / fps).max() > tolerance_s:
            problems.append("episode %d: a timestamp is off frame_index / fps by %.6f s"
                            % (e, np.abs(ts - np.arange(L) / fps).max()))
        if e in dst_eps_by.index:
            row = dst_eps_by.loc[e]
            if int(row["length"]) != L:
                problems.append("episode %d: meta/episodes says %d frames, the data has %d" % (e, int(row["length"]), L))
            idx = d_ep["index"].to_numpy() if "index" in d_ep else np.arange(start, start + L)
            lo, hi = (int(idx.min()), int(idx.max()) + 1) if L else (start, start)
            if (int(row["dataset_from_index"]), int(row["dataset_to_index"])) != (lo, hi):
                problems.append("episode %d: dataset_from/to_index say %d..%d, its rows are %d..%d"
                                % (e, int(row["dataset_from_index"]), int(row["dataset_to_index"]), lo, hi))
            for v in videos:
                span = float(row["videos/%s/to_timestamp" % v]) - float(row["videos/%s/from_timestamp" % v])
                if span > L / fps + tolerance_s:
                    unused = int(round(span * fps)) - L
                    if unused > 0 and not any("video range" in x for x in notes):
                        notes.append("episodes keep the source's video range, so the last frames of each "
                                     "episode's video are not used (episode %d: %d)" % (e, unused))
        else:
            problems.append("episode %d is in the data but not in meta/episodes" % e)
        start += L
    if int(info_a.get("total_frames", -1)) != n:
        problems.append("info.json says %s frames, the data has %d" % (info_a.get("total_frames"), n))
    if int(info_a.get("total_episodes", -1)) != len(dst_by_ep):
        problems.append("info.json says %s episodes, the data has %d" % (info_a.get("total_episodes"), len(dst_by_ep)))

    # Stats of every non-video feature, against the rows.
    numeric = [k for k in features if k not in images and k in frames]
    if stats_a is None:
        problems.append("there is no meta/stats.json")
    else:
        for k in numeric:
            if k in stats_a:
                bad = _stats_differ(stats_a[k], _stats_of(_column_array(frames[k])))
                if bad:
                    problems.append("stats.json %s %s does not match the rows" % (k, bad))
        stale = []
        for e in sorted(dst_by_ep):
            if e not in dst_eps_by.index:
                continue
            row = dst_eps_by.loc[e]
            computed = None
            for k in numeric:
                stored = {s: row["stats/%s/%s" % (k, s)] for s in _STATS_CHECKED if "stats/%s/%s" % (k, s) in row}
                if not stored:
                    continue
                computed = _stats_of(_column_array(dst_by_ep[e][k]))
                bad = _stats_differ(stored, computed)
                if bad:
                    stale.append("%d %s %s" % (e, k, bad))
        if stale:
            problems.append("per-episode stats do not match the rows in %d places, first: episode %s"
                            % (len(stale), stale[0]))
        if images and any(k in stats_a for k in images):
            notes.append("image stats are not checked (they need the decoded frames)")

    return AlignedReport(fps=fps, episodes=len(dst_by_ep), source_frames=len(src_frames), aligned_frames=n,
                         shifts=shifts, constant=sorted(constant), separation=separation, needed=needed,
                         late=late, assumed=assumed, problems=problems, notes=notes)


def _range_text(values):
    values = list(values)
    if values and values == list(range(values[0], values[0] + len(values))):
        return "%d..%d" % (values[0], values[-1]) if len(values) > 1 else str(values[0])
    return ", ".join(str(v) for v in values[:8]) + (" ..." if len(values) > 8 else "")
