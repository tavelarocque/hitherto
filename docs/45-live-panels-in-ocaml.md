# 45. Live `top` and `across` in the OCaml Incremental backend

The OCaml `Incremental` backend (`--backend ocaml`) now propagates watermarks through every operator and releases `top` and `across` bars live before `flush`, matching `runtime/hto_rt_stream.py` operator for operator.

On the four invented panels from `scripts/check_stream_live.py`, 98.9% to 99.3% of the cross-sectional rows (`relative`, `strength` and `vs_market`) come out before `flush` with a median lag of 0.20 s. Every single row matches pandas within 1e-9 relative and is emitted on the exact same push index as in the Python streaming backend.

## Signals and cutoffs

Previously each `Incr.t` node in `runtime/hto_rt_incr.ml` carried only a batch of emitted rows (`event list`, `panel`, or `universe`), so `top` and `across` had to buffer every bar until `flush`.

Now every DAG node carries a `{ rows; wm }` signal: `rows` are the rows produced by this stabilization, and `wm` is `Some w` when the node's watermark advanced to `w` on this stabilization, or `None` otherwise. The node cutoff compares both: an unchanged empty batch with an unchanged `wm` pulse stops propagation, so non-live mode and quiet subgraphs still prune as before.

## Watermark rules

The rules in `runtime/hto_rt_incr.ml` follow `runtime/hto_rt_stream.py`:

| Operator | What it does with watermark `W` | Watermark it passes on |
| --- | --- | --- |
| `input_stream` | updates its watermark on both events and `advance` | `W` if `W` exceeds its current watermark |
| `input_panel`, `input_universe` | updates its watermark only on `advance` (one symbol's row says nothing about other symbols) | `W` if `W` exceeds its current watermark |
| `bar` on a plain stream (`extend_to_end = false`) | closes the open bar if it ends at or before `W` | end of the last emitted bar, minus bar width if `at_start` |
| `bar` on a panel or panel-derived stream (`extend_to_end = true`) | closes the open bar if it ends at or before `W`, then emits empty bars up to `W` | `W`, minus bar width if `at_start` |
| `shift(s, d)` and `move_universe(u, d)` | nothing | `W + d` |
| trailing `rolling`, `ewm`, expanding `zscore` and `minmax`, scalar ops | nothing | `W` |
| `binop`, `paired`, `fill_stream`, `asof` | drains buffered rows up to the smaller side's watermark (`asof` and `fill_stream` wait on the right side's watermark) | `min(lwm, rwm)` once both sides have a watermark |
| `panel_each` | runs each seen symbol's step on `W` | `min` of `W + offset` (bound for unseen symbols) and every seen symbol's watermark; a symbol with no watermark yet holds the panel back |
| `panel_pair`, `panel_stream_pair` | runs each seen symbol's step on incoming watermarks; a new symbol in `panel_stream_pair` replays stream history and the stream's current watermark first | `min(lwm, rwm)` capped by every seen symbol's watermark; a symbol with no watermark yet holds the panel back |
| `present` | nothing | `W` |
| `top` | emits every buffered bar with `t <= W` | `W` |
| `across` (all modes) | emits every buffered bar with `t <= min(pwm, uwm)` and drops stale universe bars up to that limit | `min(pwm, uwm)` once both inputs have a watermark |

A watermark can change only when a row is emitted, never what value is computed. Non-live mode (`create ()`, default `live = false`) still works with the existing `push_*` and `flush` API and produces unchanged output.

## Live mode in the generated engine

Generated OCaml modules (`hitherto/emit_ocaml.py`) expose:

- `create ?(live = false) ... ()` and `set_live t bool` to turn live mode on or off.
- `advance t ~wm` to push an explicit watermark pulse to all inputs and stabilize.
- In live mode, each `push_*` checks that `ts >= clock` (raising `Invalid_argument` on an out-of-order push). When `ts > clock`, it first stabilizes a watermark pulse at the previous clock (`Some prev`), snapshots any feature rows released by that advance, then clears the pulse and stabilizes the new row. Feature getters return any advance-phase rows followed by the push-phase rows, keeping one call per push with the same ordering as `BaseStreamEngine._tick`.

## How it was checked

`scripts/check_ocaml_live.py` compiles three programs to OCaml, builds a native release binary with `dune`, and replays them in live mode:

1. `examples/many_stocks.hto` across the four invented panels from `scripts/check_stream_live.py` (seeds 7, 8, 9, 10: 38,796 feature rows total), and a fifth (seed 11, 9,586 feature rows) with every time floored to 100 ms, so that 1,483 of its 2,457 input rows share a timestamp with another. The fifth is checked the same way but left out of the release figures below.
2. `examples/market_beta.hto` (`paired`) on the invented beta panel from `scripts/check_ocaml_panels.py` (1,692 feature rows).
3. `live_ops.hto` (9,344 feature rows), covering `bar(..., at_start)` on both panels and panel-derived streams, `shift`, `move_universe`, `asof` on a shifted stream, `across` with `zscore`, `sum`, `count` and `demean` where panel and universe watermarks differ, and a panel pair where a new symbol has no watermark yet.

For every row of all three programs, the check requires:

- After flush, exact timestamp and missing-value parity and values within 1e-9 relative against the pandas backend.
- Exact push-index parity against `runtime/hto_rt_stream.py`: every row must be emitted on the exact same push index (or at flush) in both backends.
- Causality: no row stamped after the clock, and no row of `relative`, `strength` or `vs_market` released before the watermark reaches its bar.
- Live API checks: out-of-order pushes raise `Invalid_argument`, and explicit `advance ~wm` at an exact bar boundary releases both `present` (`relative`) and `top` (`strength`) before `flush`.

Results on the four invented `many_stocks.hto` panels (replayed at 91,000 to 108,000 rows/s in OCaml live mode):

| Feature | Rows over 4 panels | Released before flush | Lag, median | Lag, 95th percentile |
| --- | ---: | ---: | ---: | ---: |
| `relative` | 6,477 | 98.9% | 0.20 s | 0.88 s |
| `strength` | 6,444 | 99.3% | 0.20 s | 0.88 s |
| `vs_market` | 6,477 | 98.9% | 0.20 s | 0.88 s |

On `examples/market_beta.hto`, 92.6% of the 1,692 feature rows were released before flush, matching pandas and Python stream push for push.

## Real 200-stock day

`scripts/check_ocaml_live.py --only-real-day` also replayed `examples/many_stocks.hto` live on the 200 NASDAQ stocks of 30 January 2020 (529,667 input rows in `demo/data/panels/2020-01-30/`).

- Full day in OCaml live mode: 529,667 input rows in 106.53 s (4,972 rows/s). All 26,856,582 feature rows match pandas within 1e-9 relative with identical timestamps and missing values.
- Cross-sectional release on the full day: 100.0% of rows released before flush (`relative`: 4,506,431 rows, median lag 0.22 s, 95th 1.09 s; `strength`: 4,415,429 rows, median lag 0.22 s, 95th 1.10 s; `vs_market`: 4,506,431 rows, median lag 0.22 s, 95th 1.09 s).
- Push-for-push comparison against the Python streaming backend on the first 20,000 real input rows: all 221,446 feature rows match push for push within 1e-9 relative (1.45 s in OCaml vs 14.07 s in Python). Comparing the full 529,667-row day in pure Python streaming was stopped after 23 minutes because Python takes tens of minutes at 200 symbols.

## Planted bugs

Eight deliberate watermark bugs were planted by hand in `runtime/hto_rt_incr.ml` and `hitherto/emit_ocaml.py` and added to `scripts/planted_bugs.py` (routed to `scripts/check_ocaml_panels.py --run` and `scripts/check_ocaml_live.py`):

1. `bar_step` dropping the `at_start` offset from its output watermark.
2. `top` releasing bars strictly before the watermark (`t < wm_ns` instead of `t <= wm_ns`).
3. `across_bars` taking `Int64.max` rather than `Int64.min` of its inputs' watermarks.
4. `shift_step` moving the watermark the wrong way (`w - by_ns`).
5. `bar_step` releasing `extend_to_end` empty bars one bar past the watermark (`wm_ns + width_ns`).
6. Live `tick` in `emit_ocaml.py` not setting `wm_var` to `Some prev`.
7. `panel_wm` ignoring a symbol whose watermark is `None` instead of holding the panel back.
8. `move_universe` dropping `by_ns` on its output watermark.

Testing those bugs showed gaps in the first draft of `scripts/check_ocaml_live.py` (for instance, `top`'s `<` vs `<=` bug was invisible when random timestamps never landed on a bar boundary, and `bar`'s `at_start` offset bug was masked on a panel by `panel_each`'s `wm_offset` bound until tested on a panel-derived stream). Strengthening `live_ops.hto` and the exact-boundary `advance` check caught all eight bugs.

Seven more were planted afterwards, aimed at what the first eight did not touch: a live push moving the watermark to the new row rather than the previous one, a live push at the clock's own time moving the watermark, `across` releasing a bar only once the watermark is past it, a stream bar vouching for one bar past the last it emitted, a bar closing only once the watermark is past its end, and stream arithmetic releasing a lone row on its own side's watermark. Five were caught at once. The push at the clock's own time was not, because no invented panel had two rows at the same timestamp, and a real tape has many: with the bug, the rows already pushed at that time closed their bars before the rest arrived, and the bars split. The Python streaming backend had the same gap, its check passing with the same bug in `runtime/hto_rt_stream.py`. The panel of seed 11 above was added to both `scripts/check_ocaml_live.py` and `scripts/check_stream_live.py` for it, and both now fail on that bug. All seven are in `scripts/planted_bugs.py`, the Python one routed to the two streaming checks.

## Speed when not live

Watermarks cost nothing measurable when live mode is off. The non-live replay of `scripts/check_ocaml_panels.py`, with the real 200-stock day's 306,461 rows in place of the invented beta panel, took 1.38 s best of five with watermarks, and 1.33 s and 1.38 s in two runs of the code before them.

## Limits

- Live mode requires rows in non-decreasing timestamp order across all inputs. Late or out-of-order rows are rejected rather than buffered with a lateness tolerance. (Since docs/50, `set_lateness` holds rows up to a lateness.)
- Each distinct timestamp advances the watermark across every active symbol in every panel node, so live mode costs more per row than non-live mode when many symbols are active.
- The C++ backend still runs panel programs in batch only.
