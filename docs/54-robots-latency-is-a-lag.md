# 54. Robots: latency is a lag

A robot dataset stamps each frame with when something happened: the camera's exposure, the encoder's reading. A policy running on the robot gets each of them later, after readout, transport, decoding and inference. Training code that pairs the action at t with the frame stamped t gives the policy a view of the world it will never have that early. This is the same mistake as a feature that reads the future, and the compiler already had the words for it: an input's lag.

This milestone adds no syntax. It shows that the rule the compiler already applies to market data covers a robot's inputs, adds a check for the frame offsets that LeRobot's training loaders ask for, and adds an audit of a LeRobot dataset's timing, run on 51 datasets recorded in simulation.

## A robot's inputs, with their delays

`examples/robot_policy.hto` is a policy that acts ten times a second:

```
input cam_x : Stream[event, lag 40ms]    # a detection from the camera, 40 ms to arrive
input joint : Stream[event, lag 2ms]     # a joint encoder at about 500 Hz
input cmd   : Stream[event, lag 0ms]     # the command the policy itself sent

let cam_10   = bar(cam_x, 100ms, last)
let joint_10 = bar(joint, 100ms, last)
let cmd_10   = bar(cmd, 100ms, last)

let cam_seen   = shift(cam_10, 100ms)
let joint_seen = shift(joint_10, 100ms)

feature seen_x    = cam_seen
feature x_speed   = cam_seen - shift(cam_seen, 100ms)
feature joint_pos = joint_seen
feature joint_vel = joint_seen - shift(joint_seen, 100ms)
feature last_cmd  = cmd_10
feature cmd_moved = rolling(cmd_10, 300ms, trailing, sum)
label   next_cmd  = lead(cmd_10, 100ms)
```

A row stamped s is known at s plus its input's lag, so the camera's tick at t holds a detection that arrives up to 40 ms after t. On a grid of 100 ms ticks the smallest shift that covers that is one tick, and the encoder, though only 2 ms late, is read one tick back for the same reason. The command needs no shift: the policy knows what it sent the moment it sends it. That is the point of `last_cmd` and `cmd_moved`. The policy-lag experiment in a private teleoperation project found that a policy shown a 300 ms old view loses what its own last actions did, and that training on aligned data alone does not bring it back. The commands sent while the image was on its way are known at once, and a program can say so.

Two programs are refused, with their messages in `examples/*.expected`:

```
leak_robot_unaligned.hto:9:20: error: feature reads the future
  feature `seen_x` has lag +40ms, and a feature needs a lag of zero or less
  cause : input `cam_x` at 3:7 is declared with lag +40ms
  hint  : shift `cam_x` back by 40ms or more
```

The second puts the joints on the camera's clock by taking the next encoder reading after each image, `asof(cam_x, joint, forward)`, which is what interpolating between two readings does: the reading after the image can come after the policy has to act. It is refused as every forward `asof` is.

## How it is checked

`scripts/check_robot.py` runs the changed-future test with latency on invented robot episodes: a camera near 30 Hz with jitter and two dropped stretches, an encoder near 500 Hz, and a command near 10 Hz that is not sent exactly on the tick. At each cut, every input row that becomes known after the cut (stamp plus its input's lag) is given a new value, and every feature row stamped at or before the cut must come out the same.

| Check | Result |
| --- | --- |
| `robot_policy.hto`, 12 cuts on each of 4 episodes | 28,464 feature rows at or before a cut, none moved |
| `leak_robot_unaligned.hto` declared on time, data with the camera's true 40 ms | `seen_x` moved before the cut at 15 of 48 cuts |
| Streaming backend against pandas on the same episodes | 4,830 feature rows, none differ |

The second line is the test seeing the leak the checker refuses: a pipeline that stamps the camera at exposure and forgets the delay compiles, and its feature then reads rows that have not arrived. It moves at 15 cuts and not all 48 because it shows only when a camera row lands in the 40 ms just before a cut.

## Frame offsets: `hitherto.robot.check_delta_timestamps`

LeRobot describes what a training sample holds with `delta_timestamps`: for each feature, the offsets in seconds from the sample's own frame of the frames to load. ACT, the policy the teleoperation project trains, asks for each input at offset 0 and for the next `chunk_size` actions. `check_delta_timestamps` reads such a dict with the latency of each input. An input's offset must be minus its latency, rounded down to a whole frame, or earlier; labels (`action`, `next.reward`, `next.done` by default) may read ahead.

```python
from hitherto import robot

loader = robot.act_delta_timestamps(10, ["observation.images.front", "observation.state"], chunk_size=20)
report = robot.check_delta_timestamps(loader, fps=10,
    latency={"observation.images.front": "40ms", "observation.state": "2ms"})
print(report.text())
```

```
observation.images.front reads frames the policy does not have yet
  found   : offset 0 s, but this input arrives 40 ms after it is stamped
  rule    : an input's offset must be -0.1 s or earlier (1 frame at 10 fps covers 40 ms)
  hint    : observation.images.front: [-0.1 s]
observation.state reads frames the policy does not have yet
  found   : offset 0 s, but this input arrives 2 ms after it is stamped
  rule    : an input's offset must be -0.1 s or earlier (1 frame at 10 fps covers 2 ms)
  hint    : observation.state: [-0.1 s]
labels look ahead 1.9 s; inputs and labels read back 0 s
```

`report.aligned` is the dict with every input moved back by the fewest whole frames that make it available, and `report.horizon_s` is how far the labels look ahead: the horizon to give `PurgedSplit(horizon=...)` when cross-validating on the same data (docs/40). An input whose latency is not given is taken as on time and listed in `report.assumed`, so a missing number is visible rather than silently zero. `raise_if_leaky()` turns a refusal into an exception for a training script.

The check is tested on worked cases (ACT at 10 fps; two observation steps at 30 fps with a 50 ms camera, which need frames −3 and −2; a latency of exactly one frame, where the frame one back has just arrived; the policy's own past commands as an on-time input; an offset half a frame off the grid; a latency given for a key that is not asked for), on 20,000 random cases against the rule itself (it refuses exactly the offsets later than minus the latency, never suggests one that has not arrived, and never moves an offset back further than it must), and on eight planted bugs, all caught: the latency rounded down rather than up, the latency ignored, actions treated as inputs, the shift worked out from the earliest offset, a frame exactly at the boundary counted as not arrived, a declared latency taken one measured sample low, the frames read too early counted against the latency rather than whole frames, and the first usable frame of an episode worked out from the deepest offset rather than the latency.

## A dataset's timing: `audit_lerobot`

`hitherto.robot.audit_lerobot(path)` reads a LeRobot dataset folder without changing it, and `scripts/audit_lerobot.py` runs it on several:

```
python3 scripts/audit_lerobot.py DATASET ... \
    --latency observation.images.front=40ms --latency observation.state=2ms --chunk 20
```

It reports the episodes, frames and fps, which features are inputs and which labels, whether the timestamps carry real timing, frames that are not one frame after the one before, and with latencies and a chunk size the check above on the loader ACT would build.

Run read-only on every dataset folder in the teleoperation project on Dec 17 (54 folders, of which 3 hold a session log but no data files): 51 datasets, 972 episodes, 74,583 frames at 10 fps. In every one, every timestamp is exactly `frame_index / fps` (largest gap 7.6e-7 s, the float32 the column is stored in), and no frame is anything but one frame after the one before.

That is what a LeRobot dataset records: where a frame sits in its episode, not when anything was captured or reached anyone. The latency has to be measured somewhere else and declared. The teleoperation project measures it: each recording writes `teleop_frame_log.csv` beside the dataset, with the age of the operator's controller pose when it was used and the real time of each step. Over the 47 such logs (74,172 frames, 49,812 of them with a controller pose in use, which is what the first two rows are measured over):

| Measure | Median | 95th percentile | 99th percentile | Largest |
| --- | ---: | ---: | ---: | ---: |
| Age of the operator's pose when used | 13.6 ms | 36.8 ms | 417 ms | 7.5 s |
| Age of the last message from the headset | 6.2 ms | 21.1 ms | 211 ms | 5.9 s |
| Real time between two recorded steps | 100.0 ms | 103.6 ms | 116.3 ms | 1.46 s |

165 frames were flagged stale by the recorder, 456 of 73,210 steps took more than 150 ms of real time, and in one episode the real clock ended 10.18 s away from `frame_index / 10`. None of that is in the dataset. In simulation it does not move the world: the simulator advances one tick per recorded step, so `frame_index / fps` is the simulated world's true time, and a stall is wall-clock time in which the operator's hand kept moving, so the next action can jump. On a real robot the same stall would be time the world kept moving too, and a dataset with this clock would hide it.

## From a measured delay to the samples to train on

Two steps are left once the timing is known: turning measured delays into the one number a declaration takes, and keeping the samples the loader would otherwise give an unarrived frame.

`hitherto.robot.latency_from_ages(ages, quantile)` takes the age of an input's data at each frame, in seconds, and returns the smallest measured age that covers `quantile` of the frames, with how many frames are later than it, how many whole frames back that is at a given rate, and how many frames are still read before they arrived once the input has moved back that far. `scripts/frame_log_latency.py` runs it on per-frame CSV logs; blank cells are skipped, and negative ages, where the two clocks that stamped a frame disagree, are left out and counted per file:

```
python3 scripts/frame_log_latency.py LOG.csv ... --column pose_age_ms --fps 10 \
    --quantile 0.5 --quantile 0.95 --quantile 0.99 --quantile 0.999 --quantile 1
```

On the frame logs above (run Dec 18; 49 logs by then, the same 49,812 pose ages, 10 of them negative in a single log and left out):

| Quantile | Declare | Frames later than that | Frames back at 10 fps | Read before they arrived |
| ---: | ---: | ---: | ---: | ---: |
| 0.5 | 13.56 ms | 24,889 | 1 | 1,616 |
| 0.95 | 36.85 ms | 2,490 | 1 | 1,616 |
| 0.99 | 417.21 ms | 498 | 5 | 457 |
| 0.999 | 5,669.56 ms | 49 | 57 | 46 |
| 1 | 7,525.31 ms | 0 | 76 | 0 |

The tail decides the declaration. Up to the 95th percentile the shift is one frame; covering 99% of frames takes five, and the rare stalls of several seconds would take dozens. The last column is the number to choose by. The input moves back by whole frames, so at 10 fps the median and the 95th percentile come to the same thing: data up to 100 ms old has arrived, and 1,616 of the 49,802 frames (3.2%) are older than that. Which quantile to declare is a choice about how many such frames training may see, and the report states that number rather than hiding it. These are the operator's ages, which bear on the action labels; a camera or encoder logged the same way would be read the same way.

For the episode starts, `TimestampReport.first_usable_frame` is the first frame of an episode at which every input's latest arrived frame lies inside the episode, and `hitherto.robot.usable_indices(episode_lengths, first_usable_frame)` gives the positions of the samples to keep:

```python
import torch
from hitherto import robot

report = robot.audit_lerobot(path, latency={"observation.images.front": "40ms"}, chunk_size=20)
keep = robot.usable_indices(report.episode_lengths, report.first_usable_frame)
train_set = torch.utils.data.Subset(dataset, keep)   # dataset: the LeRobotDataset, every episode loaded
```

`scripts/audit_lerobot.py ... --chunk 20 --indices keep.txt` writes the same positions, one per line. `check_robot.py` compares `usable_indices` with LeRobot's own clamp, `max(ep_start, min(ep_end - 1, abs_idx + delta))`, on 300 random cases of episode lengths, rates, latencies and history lengths, and they agree on every sample.

## What this does not show

- No real robot. The latencies in `robot_policy.hto` and in the examples above are typical numbers, not measurements of any robot's camera or bus. The only latencies measured here are the operator's, from the teleoperation project's logs, and they bear on the action labels, not on what the policy sees.
- Latency is declared as one number per input. Real latency varies frame to frame (the table shows how much); the program checks against the number declared, as it always has, and a declaration below the true worst case is believed.
- The check rounds a latency up to whole frames. A policy that can act between frames, or a loader that interpolates between them, is outside it; interpolation between two frames reads the later one and is refused in a program for that reason.
- LeRobot's own loader refuses an offset more than `tolerance_s` off a whole frame, then rounds each offset to the nearest frame (`round(d * fps)`). The off-grid rule here is the same test; on 20,000 random offsets near the grid the two agreed every time. A different loader that resamples or interpolates is outside this check.
- At the start of an episode LeRobot clamps a frame index that falls before the first frame to the first frame and marks it in `<key>_is_pad`. With an input moved back one frame, the first sample of each episode is therefore given its own frame, the one that has not arrived, unless the training code drops samples whose input is padding. On the 51 datasets above that is 972 samples of 74,583, about 1.3%. `audit_lerobot` reports this count, with the first frame of each episode a sample can safely start from.
- The two new refused programs' `.expected` text was written from the Python checker; `dune test` compares it byte for byte with the OCaml compiler's, and passes.

docs/55 checks the offsets LeRobot's training script builds from a policy's config, rather than a dict written by hand, for 18 of its policies.
