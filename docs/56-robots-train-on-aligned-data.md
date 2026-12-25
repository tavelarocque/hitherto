# 56. Robots: training stock LeRobot on aligned data

docs/55 ended on a gap. LeRobot 0.7.1's training script builds its frame offsets from the policy's config and takes no dict of its own, so the offsets `check_delta_timestamps` suggests cannot be handed to it. Every one of the 18 policies modelled there reads its cameras and state at the current frame, so with any input latency at all, stock training pairs each action with observations the robot would not yet have had.

The way around it is in the data rather than the loader. Moving every input back d frames pairs action t with the observations of frame t − d; so does moving every label forward d frames, and that second form needs nothing from the loader. An aligned copy of a dataset does exactly that: in each episode, aligned frame k keeps the source's observations of frame k and takes the action, `next.*` and `complementary_info.*` of source frame k + d, and the episode loses its last d frames. The cameras' video files can be copied byte for byte, because frame k's images are the ones the copy keeps. Stock LeRobot then trains on the copy with its own offsets, and the action at offset 0 is d frames younger than every input.

Hitherto does not write the copy. It checks one: `hitherto.robot.audit_aligned` reads a copy and its source and says what the copy actually does, and `scripts/lerobot_check_aligned.py` confirms that through LeRobot's own loader.

## Choosing d

d is the most whole frames any input needs, as docs/54 rounds them: an input with latency L at f frames per second needs ⌈L·f⌉ frames (less a 0.1 ms tolerance). A camera 40 ms late at 10 fps needs 1; the same camera at 30 fps needs 2; a state read in 2 ms needs 1 at any rate. One d serves every input when the cameras keep frame k, because each input is then exactly d frames older than the action, which covers any input that needs d or fewer. An input that needs fewer frames than d is simply older than it has to be.

The copy is shorter by d frames per episode. On a 50-episode dataset at 10 fps, d = 3 drops 150 of 3,147 frames (4.8%). That is the same count `usable_indices` leaves out when the offsets are shifted in a training script of your own instead (docs/54): either way, d frames per episode have no partner, at the start of the episode in one form and at the end in the other.

## Checking a copy

```
python3 scripts/audit_aligned.py SOURCE ALIGNED \
    --latency observation.images.front=40ms --latency observation.images.wrist=40ms \
    --latency observation.state=2ms
```

On that 50-episode dataset and a copy aligned by 3 frames:

```
aligned copy: 50 episodes, 2997 of the source's 3147 frames kept, at 10 fps
  action                                 source frame k+3
  complementary_info.discrete_penalty    source frame k+3
  next.done                              source frame k+3
  next.reward                            source frame k+3
  observation.images.front               source frame k
  observation.images.wrist               source frame k
  observation.state                      source frame k
input observation.images.front is 3 frames older than the action; its latency needs 1: covers
input observation.images.wrist is 3 frames older than the action; its latency needs 1: covers
input observation.state is 3 frames older than the action; its latency needs 1: covers
note   : episodes keep the source's video range, so the last frames of each episode's video are not used (episode 0: 3)
note   : image stats are not checked (they need the decoded frames)
OK
```

With `--latency observation.images.front=350ms` the same copy is refused: that camera needs 4 frames at 10 fps and has 3, so the report says `LATE` and the script exits 1. An input given no latency is taken as on time and listed on an `assumed on time` line, so a missing number is visible rather than silently zero, as in docs/54.

How it reads the copy. For each episode and each column it finds the one shift s at which the copy's values equal the source's, k against k + s, exactly; random sensor data matches at one shift only. A video key is not decoded. LeRobot decodes it at the row's `timestamp` plus the episode's `from_timestamp`, so its shift is read from those two. A column whose values match at no single shift (scrambled, or rebuilt wrongly) is reported, and so is one constant enough to match at several, whose shift cannot be seen. All labels must move together.

What else it checks, each of which a hand-written aligner can get wrong: the same episodes as the source; `frame_index` 0 to L − 1 in every episode and `index` 0 to N − 1 in order; each episode's `length` and `dataset_from_index` and `dataset_to_index` against its rows; `info.json`'s `total_frames` and `total_episodes`; timestamps on the frame grid; every decode time inside its episode's video range; and `stats.json` and the per-episode stats in `meta/episodes` against a recomputation from the rows (min, max, mean, std, count) for every feature that is not an image. Image stats need decoded frames and are not checked. A policy that normalizes its cameras with the dataset's mean and std reads them, so an aligner should keep the source's (they differ from the copy's only by the frames dropped) or recompute them.

The note about video ranges is expected. An aligner that copies the videos keeps each episode's `from_timestamp` and `to_timestamp`, so the last d frames of each episode's video are never decoded. LeRobot accepts that, as the next section shows.

## Through LeRobot's own loader

```
python3 scripts/lerobot_check_aligned.py SOURCE ALIGNED --chunk 20
```

This needs `lerobot[dataset]` and torch, so CI does not run it. It loads every sample of both datasets with `LeRobotDataset` and checks that each column and each camera's decoded image in the copy equals the source at k plus the shift `audit_aligned` found, bit for bit, and that each input differs from the source at the action's frame, which shows the comparison can tell the two apart. On the copy above, with LeRobot 0.7.1: all 2,997 samples load; the action and the three other labels equal the source at k + 3 in 2,997 of 2,997; the state and both cameras equal the source at k in 2,997 of 2,997 and differ from it at k + 3 in all 2,997. With `--chunk 20` it also loads the first and last frame of every episode with a 20-step action chunk and one frame of image history, as a chunked policy trains: all 100 load, with 951 action steps padded at episode ends and no complaint about the unused video frames.

## Limits

- One shift per input, from 0 to d. Tabular inputs move by rewriting their column; a camera moves without re-encoding by moving its episode's `from_timestamp` forward, which is how `audit_aligned` reads a camera's shift. A shift below 0 would read before the episode starts, so an input can be made older than the action by at most d frames.
- d frames per episode are lost. An episode of d frames or fewer has none left; an aligner must refuse it or drop it, and a dropped episode is reported as a missing episode.
- `audit_aligned` checks what the copy pairs, not whether the latencies declared are right; that is docs/54's measured-delay step, and the choice of quantile there decides how many frames are still read too early.
- Only LeRobot v3 datasets with their parquet layout are read. Image datasets (frames stored as images rather than videos) are not traced, because their bytes would have to be compared one by one.

## How it is tested

`scripts/check_robot_aligned.py`, run in CI, writes small v3 datasets with random float columns and two video keys, makes aligned copies with a helper of a few lines, and checks:

1. A correct copy: every shift found, each input d frames older than the action, the unused video frames noted, no problem; a latency needing exactly d frames covered and one needing d + 1 late; a latency for a key that is not an input refused; a copy whose cameras decode one frame later, read from `from_timestamp`.
2. Twelve broken copies, each reported: `stats.json` or the per-episode stats left from the source, `dataset_from_index` and `dataset_to_index` not renumbered, an episode length left, `info.json`'s `total_frames` left, `index` not renumbered, timestamps off the grid, an episode dropped, a video range cut short of its decode times, a label left behind, the state moved with the action (no separation, so a latency is late), and a column scrambled.
3. 300 random copies with random episode lengths, delays and shifts for the state and the cameras: the shifts and separations found are the ones made, with no problem.
4. `scripts/audit_aligned.py` on a written pair: exit 0 when covered, 1 when late (a latency in bare seconds), 2 for a missing folder and for a latency on an unknown key.
5. Six planted bugs, all caught: the separation taken the wrong way round, the frames a latency needs rounded down, the last possible shift not tried, the standard deviation with one degree of freedom less, decode times past the video range not checked, and `dataset_from_index` and `dataset_to_index` not checked.
