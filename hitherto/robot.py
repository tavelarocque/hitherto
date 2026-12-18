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

`audit_lerobot` reads a LeRobot dataset folder and reports its timing.
"""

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
    frame = 1.0 / float(fps)
    obs = [round(-(n_obs_steps - 1 - i) * frame, 9) for i in range(n_obs_steps)]
    out = {key: list(obs) for key in input_keys}
    out[action_key] = [round(i * frame, 9) for i in range(chunk_size)]
    return out
