# 46. Live `top` and `across` in the C++20 backend

The C++20 backend (`--backend cpp`) now emits a live streaming `StreamEngine` for panel and universe programs, propagating watermarks through every operator and releasing `top` and `across` bars as soon as all inputs have reached them. It matches `runtime/hto_rt_stream.py` and the OCaml Incremental backend operator for operator.

On the four invented panels from `scripts/check_stream_live.py`, 98.9% to 99.3% of the cross-sectional rows (`relative`, `strength` and `vs_market`) come out before `flush` with a median lag of 0.20 s. Every row matches pandas within 1e-9 relative and is emitted on the exact same push index as in the Python streaming backend.

## What was built

Previously `hitherto/emit_cpp.py` generated `class StreamEngine` only when every causal feature used streams and numbers; panel programs ran in batch through `run(...)` alone.

Now:

- Stream-only causal programs still emit the existing `class StreamEngine` backed by `hto_rt::stream::*`, untouched so single-stream latency does not change.
- Causal panel and universe programs emit `class StreamEngine` (same class name) backed by a new `hto_rt::live` namespace in `runtime/hto_rt.hpp`.
- `hto_rt::live` covers panels, universes, `present`, `top`, `across` (`count`, `sum`, `mean`, `demean`, `zscore`, `rank`), panel and stream arithmetic, backward `asof`, `fill` (scalar, stream, panel), `bar` (with `extend_to_end` and `at_start`), trailing `rolling` (own-rows), `ewm`, expanding `zscore` and `minmax`, `shift`, trailing `paired` (own-rows), and the math and conditional intrinsics (`abs`, `log`, `exp`, `sqrt`, `sign`, `clip`, `gt`..`ne`, scalar-branch `where`).

## API

For panel and universe programs, `hitherto_gen::StreamEngine` provides:

- `explicit StreamEngine(bool is_live_ = false)` (or `StreamEngine(double p1, ..., bool is_live_ = false)` when the program has `Num` inputs; the flag was called `live` until a number input of that name clashed with it, docs/49).
- `set_live(bool)` and `live()` to control live mode.
- `intern(std::string_view)` returning an integer `hto_rt::live::SymId`, plus `symbol_name(SymId)` and `symbols()`.
- `push_<stream>(std::int64_t ts, double value)` for stream inputs.
- `push_<panel>(SymId sym, std::int64_t ts, double value)` and `push_<panel>(std::string_view sym, std::int64_t ts, double value)` for panel inputs.
- `push_<universe>(SymId sym, std::int64_t ts)` and `push_<universe>(std::string_view sym, std::int64_t ts)` for universe inputs.
- `advance(std::int64_t wm)` to push an explicit watermark pulse to every input.
- `flush()` to close open bars, extend panel bars to the end of the sample, and drain buffered operators. Pushing or advancing after `flush()` throws `std::runtime_error`.
- Per-feature getters `<feature>()` returning `const hto_rt::live::PanelBatch&` (rows of `{SymId sym, int64_t ts, double value}`) for panel features and `const hto_rt::stream::Batch&` (`{int64_t ts, double value}`) for stream features, holding the rows produced by the last call.

In live mode, each `push_*` checks that `ts >= clock` and throws `std::invalid_argument` on an out-of-order push. When `ts > clock`, it first runs a watermark-only step at the previous `clock` and keeps any rows released by that advance, then runs the new row and appends its rows to the same feature output buffers. A push at `ts == clock` does not move the watermark.

## Watermark rules and low-allocation design

Every operator in `hto_rt::live` follows the watermark rules of `runtime/hto_rt_stream.py`:

| Operator | What it does with watermark `W` | Watermark it passes on |
| --- | --- | --- |
| `InputStream` | updates its watermark on both events and `advance` | `W` if `W` exceeds its current watermark |
| `InputPanel`, `InputUniverse` | updates its watermark only on `advance` | `W` if `W` exceeds its current watermark |
| `LiveBar` (`extend_to_end = false`) | closes the open bar if `W >= cur_end` | `last_end`, minus bar width if `at_start` |
| `LiveBar` (`extend_to_end = true`) and `PanelBar` | closes the open bar if `W >= cur_end`, then emits empty bars up to `W` | `W`, minus bar width if `at_start` |
| `map_*_shift`, `map_move_universe` | nothing | `W + by_ns` |
| trailing `rolling`, `ewm`, expanding `zscore` and `minmax`, scalar ops | nothing | `W` |
| `LiveBinop`, `LiveCmp`, `LivePaired`, `LiveFillStream`, `LiveAsof` | drains buffered rows up to the other side's watermark | `min(lwm, rwm)` once both sides have a watermark |
| `PanelPair`, `PanelStreamPair`, `PanelStreamAsof` | drains ready symbols on incoming watermarks; a new symbol in a panel-stream pair replays stream history and the stream watermark first | `min(lwm, rwm)` capped by every symbol's watermark; a symbol with no watermark yet holds the panel back |
| `map_present` | nothing | `W` |
| `LiveTop` | emits every buffered bar with `t <= W` | `W` |
| `LiveAcrossStream`, `LiveAcrossPanel` | emits every buffered bar with `t <= min(pwm, uwm)` and drops stale universe bars up to that limit | `min(pwm, uwm)` once both inputs have a watermark |

A watermark can change only when a row is emitted, never what value is computed.

To keep per-event latency low with many active symbols:

- Symbols are interned once in `SymTable` to dense `uint32_t` IDs (`SymId`). Lookups by `std::string_view` use C++20 transparent hashing with zero heap allocation, and callers with integer locates can pass `SymId` directly.
- Per-symbol operator states live in flat `std::vector` arrays indexed through a dense `sym_to_slot_` table rather than `std::map<std::string, ...>`.
- Stateless and pass-through unary panel operators (`rolling`, `ewm`, `zscore`, `minmax`, `shift`, math/scalar ops) advance their panel watermark in O(1) without iterating symbols.
- `PanelBar` tracks `next_bar_due_` (the earliest open or next empty bar end across symbols) and skips scanning symbols on every watermark inside the same bar.
- `PanelPair`, `PanelStreamPair` and `PanelStreamAsof` propagate watermarks lazily using generation counters plus compact `lagging_slots_` and `wait_*_slots_` lists, so watermarks that cannot drain any queued row do O(1) work.
- `PanelStreamAsof` shares one flat `std::vector<Event>` of stream history across all symbols with a per-symbol cursor.
- `LiveTop` and `LiveAcross*` recycle bar vectors in internal pools, and `LiveAcross*` tests universe membership in O(1) with a generation-stamped array (`member_mark_`) instead of allocating per-bar sets.

## How it was checked

`scripts/check_cpp_live.py` compiles four programs to C++20 with Apple Clang 21.0.0 (`/usr/bin/clang++ -std=c++20 -O2 -ffp-contract=off -Wall -Wextra -Werror`) and replays them in live mode:

1. `examples/many_stocks.hto` across the four invented panels (seeds 7, 8, 9, 10: 38,796 feature rows total) plus seed 11 (9,586 feature rows, timestamps snapped to 100 ms so many rows share a timestamp).
2. `examples/market_beta.hto` (`paired`) on the invented beta panel (1,692 feature rows).
3. `live_ops.hto` (9,344 feature rows): `bar(..., at_start)` on panels and panel-derived streams, `shift`, `move_universe`, `asof` on a shifted stream, `across` with `zscore`/`sum`/`count`/`demean` where panel and universe watermarks differ, and `hold_none_wm` where a new symbol has no watermark yet.
4. `extra_ops.hto` (19,844 feature rows): `ewm`, expanding `zscore` and `minmax`, `neg`, math and conditional intrinsics (`abs`, `log`, `exp`, `sqrt`, `sign`, `clip`, `gt`, `lt`, `where`), `fill(panel, panel)`, `fill(panel, stream)`, `stream - panel`, `paired(panel, panel)`, `paired(stream, panel)`, and a declared `Universe` input.

Every row of all four programs is checked for pandas parity within 1e-9 relative (exact timestamps and missing values), exact push-index parity with `runtime/hto_rt_stream.py`, and causality (no row stamped after the clock, and cross-sectional rows only once the watermark reaches them). The API check also verifies out-of-order push refusal, exact bar-boundary `advance` releasing both `present` and `top`, and refusal of pushes after `flush`.

Results on the four invented `many_stocks.hto` panels (replayed at 1.76M to 2.64M rows/s):

| Feature | Rows over 4 panels | Released before flush | Lag, median | Lag, 95th percentile |
| --- | ---: | ---: | ---: | ---: |
| `relative` | 6,477 | 98.9% | 0.20 s | 0.88 s |
| `strength` | 6,444 | 99.3% | 0.20 s | 0.88 s |
| `vs_market` | 6,477 | 98.9% | 0.20 s | 0.88 s |

On `examples/market_beta.hto`, 92.6% of the 1,692 feature rows were released before flush.

## Real 200-stock day and speed

`scripts/check_cpp_live.py --only-real-day` replayed `examples/many_stocks.hto` live on the 200 NASDAQ stocks of 30 January 2020 (529,667 input rows in `demo/data/panels/2020-01-30/`), compiled with Apple Clang 21.0.0 (`-std=c++20 -O2 -ffp-contract=off`):

- Full day parity: all 26,856,582 feature rows match pandas within 1e-9 relative with identical timestamps and missing values (pandas batch took 4.28 s).
- Cross-sectional release on the full day: 100.0% released before flush (`relative`: 4,506,431 rows, median lag 0.22 s, 95th 1.09 s; `strength`: 4,415,429 rows, median lag 0.22 s, 95th 1.10 s; `vs_market`: 4,506,431 rows, median lag 0.22 s, 95th 1.09 s).
- Push-for-push comparison against `runtime/hto_rt_stream.py` on the first 20,000 real input rows: all 221,446 feature rows match push for push within 1e-9 relative (0.0172 s in C++ vs 13.78 s in Python).
- Compute-only speed on the full 529,667-event day (best of three):
  - Pre-interned `SymId`: 1.386563 s (2,617.8 ns/event, 382,000 events/s, 19.37M feature rows/s).
  - With `std::string_view` lookup per event: 1.415422 s (2,672.3 ns/event, 374,211 events/s).

The stream-only `StreamEngine` is untouched by this change. To check that, `scripts/bench_cpp_itchbook.py` (500,000 ticks, 1,000,010 book messages) was run three times on the tree before this change and three times on the tree after it, alternating between the two:

| Run | End-to-end (FastBook + StreamEngine), ns per book message | Standalone StreamEngine, ns per tick |
| --- | ---: | ---: |
| Before this change | 21.0, 21.1, 21.0 | 26.6, 26.6, 26.5 |
| After this change | 21.3, 21.0, 21.0 | 26.5, 26.5, 27.9 |

The two are the same within the noise of the machine.

## Planted bugs

Twelve deliberate bugs were planted by hand in `runtime/hto_rt.hpp` and `hitherto/emit_cpp.py`, verified individually against `scripts/check_cpp_live.py`, and added to `scripts/planted_bugs.py`:

1. `LiveBar` dropping the `at_start` offset on its output watermark.
2. `PanelBar` extending empty bars one bar past the watermark (`wm_ns + width_ns_`).
3. `LiveTop` releasing bars strictly before the watermark (`< wm_ns` instead of `<= wm_ns`).
4. `LiveAcrossPanel` releasing bars strictly before the watermark (`< limit` instead of `<= limit`).
5. `LiveAcrossPanel` taking `std::max` instead of `std::min` of its inputs' watermarks.
6. Live `tick` in `emit_cpp.py` moving the watermark on a push at the clock's own time (`ts >= clock_`).
7. Live `tick` in `emit_cpp.py` advancing the watermark to the new row `ts` instead of `clock_`.
8. `PanelPair` ignoring a symbol whose watermark is `nullopt` instead of holding the panel back.
9. `map_panel_shift` moving the watermark the wrong way (`*in.wm - by_ns`).
10. `map_move_universe` dropping `by_ns` on its output watermark.
11. `PanelUnary` sharing slot 0's operator state across all symbols.
12. `SymTable::intern` returning `0` on repeat lookups, mixing up interned symbol IDs.

Every one of the twelve compiled cleanly and failed `scripts/check_cpp_live.py`; no test strengthening was needed because `live_ops.hto`, seed 11 (shared timestamps), and the exact-boundary `advance` check already covered every case.

Six more were planted afterwards by someone who had not written the engine, and each was caught by `scripts/check_cpp_live.py`:

13. `LiveBar` passing on `last_end + width` instead of `last_end` as its watermark.
14. `LiveBar` closing a bar only when the watermark is past its end (`>` instead of `>=`).
15. `LiveBinop` checking a lone row against its own side's watermark instead of the other side's.
16. `LiveAsof` passing on the larger of its two watermarks instead of the smaller.
17. `LiveAcrossStream` releasing bars strictly before the watermark.
18. `PanelStreamAsof` matching only stream rows strictly before the panel row (`<` instead of `<=`). Only seed 11, where rows share a timestamp, catches this one.

A seventh was tried and dropped because it changes nothing a caller can see: deleting the `update_wm(ent.lwm, *pwm_)` call in `PanelStreamAsof::catch_up_wm_only`. That symbol's watermark then catches up at the next pulse instead, and every row still comes out on the same push. It passed the invented panels and the real day, both the full-day parity and the 20,000-row push-for-push comparison.

Bugs in `runtime/hto_rt.hpp` and `hitherto/emit_cpp.py` are checked by both `scripts/check_cpp_live.py` and `scripts/check_cpp_backend.py`, so a future bug in the batch half of either file is not judged by the live check alone.

## Limits

- Live mode requires rows in non-decreasing timestamp order across all inputs and throws `std::invalid_argument` on out-of-order rows rather than buffering late arrivals. (Since docs/50, `set_lateness` holds rows up to a lateness.)
- Centred `rolling` and `paired` windows, `ever`, `as_of`, `latest_revision`, and `clip`/`where` with non-scalar bounds or branches are not emitted in `StreamEngine` and run in batch `run(...)` only.
- The C++20 live runtime is verified by differential, push-parity and planted-bug tests rather than formal extraction.
