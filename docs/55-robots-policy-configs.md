# 55. Robots: the offsets a policy asks for

docs/54 checks a `delta_timestamps` dict: the frame offsets a LeRobot training loader reads for each feature. With LeRobot's own training script nobody writes that dict. `make_dataset` builds it from the policy's config, from three properties every policy config has (`observation_delta_indices`, `action_delta_indices`, `reward_delta_indices`), and in LeRobot 0.7.1 there is no setting that passes a dict of your own instead (`lerobot/datasets/factory.py`, `make_dataset` and `resolve_delta_timestamps`). So the question docs/54 answers for a dict is really a question about a config, and this milestone answers it there.

It adds no syntax. `hitherto.robot.policy_delta_timestamps` builds the dict LeRobot builds, for 18 of the 31 policy types LeRobot 0.7.1 registers, and `scripts/check_policy_config.py` checks a policy's `config.json` against the latency of each input before any training runs.

## What each policy reads

At LeRobot 0.7.1's defaults, in frames relative to the sample's own frame:

| Policy | Observations | Actions | Rewards |
| --- | --- | --- | --- |
| `act` | nothing asked, so the current frame | 0 to 99 | |
| `pi0`, `pi0_fast`, `pi05` | nothing asked, so the current frame | 0 to 49 | |
| `dm05` | nothing asked, so the current frame | 0 to 49 | |
| `xvla`, `wall_x`, `wall_oss_05`, `nat_vla` | nothing asked, so the current frame | 0 to 31 | |
| `molmoact2` | nothing asked, so the current frame | 0 to 29 | |
| `eo1` | nothing asked, so the current frame | 0 to 15 | |
| `smolvla`, `evo1` | 0 | 0 to 49 | |
| `g05` | 0 | 0 to 15 | |
| `diffusion` | −1, 0 | −1 to 62 | |
| `multi_task_dit` | −1, 0 | −1 to 30 | |
| `vqbet` | −4 to 0 | −4 to 6 | |
| `tdmpc` | 0 to 5 | 0 to 4 | 0 to 4 |

"Nothing asked" is the common case and the easy one to miss. When a policy's `observation_delta_indices` is `None`, `resolve_delta_timestamps` puts no entry for its cameras or state in the dict at all, and the loader then hands the policy the frame at the sample's own index: offset 0, with no time axis. A check that only reads the dict would see no observation keys and pass. `policy_delta_timestamps` therefore lists such a key at `[0.0]`, the frame the loader gives it; `current_frame=False` returns exactly LeRobot's dict instead. The other fields follow the configs: `pi05` with `use_visual_memory` or `use_proprioceptive_memory` reads `memory_frames` frames spaced `memory_stride` apart for its cameras or its state, and the history policies read `n_obs_steps` frames ending at the current one.

## Every one of them reads the current frame

Every row of the table reads each camera and each state at offset 0, eleven of them by asking for nothing. An input that arrives any time after it is stamped is not there at offset 0, so for every modelled policy any measured latency leaks, at any frame rate. The fix the check suggests is the same whatever the policy: move the input back by the fewest whole frames that cover its latency. For one camera on `act`:

| Latency | At 10 fps | At 30 fps |
| ---: | ---: | ---: |
| 2 ms | −0.1 s (1 frame) | −0.033 s (1 frame) |
| 40 ms | −0.1 s (1 frame) | −0.067 s (2 frames) |
| 100 ms | −0.1 s (1 frame) | −0.1 s (3 frames) |
| 417 ms | −0.5 s (5 frames) | −0.433 s (13 frames) |

The first row is the point of the table. A state read over a bus in 2 ms is not available at the frame it is stamped with; it costs one whole frame at any rate, because the loader reads whole frames. The last row is the 99th percentile of the operator delays measured in docs/54.

A policy with history moves its whole window. `diffusion` with two observation steps at 10 fps and a 60 ms camera reads frames −1 and 0, and the check suggests −2 and −1:

```
python3 scripts/check_policy_config.py dp.json --fps 10 --latency observation.image=60ms
```
```
policy diffusion (as in lerobot 0.7.1) at 10 fps:
  observation.image                  frames -1, +0
  observation.state                  frames -1, +0
  action                             frames -1 to +14 (16)
observation.image reads frames the policy does not have yet
  found   : offset 0 s, but this input arrives 60 ms after it is stamped
  rule    : an input's offset must be -0.1 s or earlier (1 frame at 10 fps covers 60 ms)
  hint    : observation.image: [-0.2 s, -0.1 s]
assumed on time (no latency given): observation.state
labels look ahead 1.4 s; inputs and labels read back 0.1 s
```

(`dp.json` is `{"type": "diffusion", "n_obs_steps": 2, "horizon": 16, "input_features": {"observation.image": {}, "observation.state": {}}, "output_features": {"action": {}}}`.)

## Checking a config

```
python3 scripts/check_policy_config.py pretrained_model/config.json --dataset DATASET \
    --latency observation.images.top=45ms --latency observation.state=3ms
```

The policy type comes from the config's `type` field (or `--type`), and fields the config leaves out take LeRobot's defaults. The feature keys come from `--feature`, else from the dataset's `meta/info.json`, else from the config's `input_features` and `output_features`; the frame rate from `--fps`, else the dataset. `--rename` maps a dataset key to the policy's name for it, as LeRobot's `--rename_map` does. A bare number in `--latency` is seconds. The script prints the frames each key reads and docs/54's report, and exits 0 when every input has arrived, 1 when one has not, and 2 when the config cannot be read or its policy is not modelled.

In Python, the same in two calls:

```python
from hitherto import robot

delta = robot.policy_delta_timestamps("smolvla", 30, features, config)
report = robot.check_delta_timestamps(delta, 30, latency={"observation.images.top": "45ms"})
```

`report.aligned` is the dict with every input moved back. A training script that builds its own `LeRobotDataset` can pass it as `delta_timestamps`. With LeRobot's own `train` script it cannot be passed in 0.7.1, and for a policy that asks for nothing it would also give each camera a time axis of length one that the policy's code may not expect. Moving every input back k frames is the same as moving every label forward k frames, so either way the change belongs in the training code or the data. The check says what the loader reads; it does not change how LeRobot trains.

## Policies not modelled

Thirteen of the 31 types are refused by name, with the reason. Nine read future camera frames or states as prediction targets: the world-model policies `cosmos3_nano`, `cosmos3_edge`, `fastwam`, `flux3`, `lawam`, `lingbot_va`, `longwam` and `vla_jepa` (the last only with its world model on), and `praxis`, which reads a window of future observations. `lingbot_vla_v2` reads a future camera frame when `align_params` is set. For these a future observation is a label, and the check cannot tell a label from a leak by its key, because the same key is read both as an input at frame 0 and as a target ahead of it. `groot` takes its action horizon from the model files, `fineart_vla` has no delta indices of its own, and `gaussian_actor` is an online reinforcement-learning actor. For any of them, `policy_delta_timestamps(..., indices={...})` takes the indices by hand.

`tdmpc` is modelled, and the check always refuses it: it reads observations 0 to 5 because the later five are the targets of its latent dynamics model. That refusal is correct about what the loader hands over and wrong about what the policy acts on; a `tdmpc` run is read with that in mind.

## How it is tested

`scripts/check_robot_policies.py`, also run in CI:

1. The indices of all 18 types at LeRobot 0.7.1's defaults, written out by hand from each `configuration_<type>.py`; non-default configs (diffusion with three observation steps, `pi05` with each kind of memory, `tdmpc`'s rewards, `vqbet`'s tokens, `g05` with history); the type read from a config; renamed keys; `current_frame=False` giving exactly LeRobot's dict; indices given by hand; a policy that is not modelled, an unknown type, a zero, a boolean and a string where a whole number belongs, all refused.
2. 3,000 random cases of policy, config, dataset keys, frame rate and latencies: every action, reward and observation offset is its index over the frame rate, every observation key is listed, and a key is refused exactly when its latest offset is after minus its latency in whole frames, with the hint ending at that frame.
3. The script on written configs and a written dataset: a late camera on `act` (exit 1 with the hint), the same with no latency (exit 0), `diffusion` on a 30 fps dataset with a 50 ms wrist camera, which needs two frames, a policy that is not modelled (exit 2), a config that is not an object, `--type` with a latency in seconds.
4. Five planted bugs, all caught: diffusion's actions starting at the current frame, an observation key that asks for nothing left out, `pi05`'s memory without its stride, camera keys given the observation indices rather than the image ones, and `vqbet`'s actions one token short.

When this was written, the indices were also checked against LeRobot's own code, run from the 0.7.1 wheel's source: every property of the 18 config classes on 201 configs per type (18,090 values), and 5,400 random datasets through `resolve_delta_timestamps` itself. None differ, and every type LeRobot registers is either modelled or refused by name. That check needs LeRobot's source, so CI does not repeat it; a newer LeRobot needs it run again before `LEROBOT_VERSION` is moved.

docs/56 takes the change into the data: a copy of the dataset aligned for latency, which stock LeRobot trains on unchanged, and how to check one.
