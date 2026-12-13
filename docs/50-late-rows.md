# 50. Late rows in live mode

Live mode in all four live engines (the Python streaming backend, OCaml Incremental, C++20 and Rust) needed rows in time order across every input, and refused any row earlier than the last. Real feeds deliver rows a little out of order. Each live engine now takes a lateness: a row may come up to that much earlier than the latest row seen, and the engine puts it back in its place before the operators see it.

## The rule

- `set_lateness(L)` takes nanoseconds, before the first push. It applies in live mode only. With `L = 0`, the default, nothing changes: a row goes straight in, and a row earlier than the clock is refused as before.
- A row is taken if it is at or after the floor. The floor is the latest row seen less `L`, or the latest row already let in, if that is later. A row before the floor is refused, and nothing in the engine changes.
- A row that is taken waits until the latest row seen is `L` past it (its time is at or before the latest less `L`). Then it goes in, with the others it waited with, in time order. Rows with equal times go in in the order they came.
- `advance(wm)` lets in the held rows up to `wm`, then moves the watermark as before. `flush` lets in every held row, then closes every open bar.
- A getter returns every row that came out of the last call. One push can let several held rows in, or none.

The operators see the rows in time order, exactly as if they had been pushed that way. So what is computed does not change, only when it comes out: every feature row has the same bits as in an in-order replay, up to `L` later. Look-ahead is still refused for the same reason: a held row has not gone in, so nothing reads it until it does.

The second half of the floor matters only after `advance`. If `advance(wm)` lets in rows up to `wm`, a row before them would reach the operators out of order. It is refused, though it is within the lateness.

## API

| Backend | Set | Read | A row too late |
| --- | --- | --- | --- |
| Python streaming | `eng.set_lateness(ns or Timedelta)` | `eng.lateness` | `ValueError` |
| C++20 | `eng.set_lateness(ns)` | `eng.lateness()` | `std::invalid_argument` |
| Rust | `eng.set_lateness(ns)?` | `eng.lateness()` | `Err(String)` |
| OCaml Incremental | `set_lateness t ns` | `lateness t` | `Invalid_argument` |

A negative lateness is refused (`ValueError`, `std::invalid_argument`, `Err`, `Invalid_argument`), and so is a change after the first push (`RuntimeError`, `std::runtime_error`, `Err`, `Failure`). The message for a row too late is the same everywhere: `live mode takes rows at most L ns late: got T, but rows before F are closed`.

Each runtime has a small heap for the held rows, ordered by time and then by order of arrival: `_held` with `heapq` in Python, `hto_rt::live::LateRows` in C++ and Rust, `Hto_rt_incr.Late_rows` in OCaml. In the generated engines each push either feeds its row in through a private `feed_<input>` or holds it, and `release` feeds held rows in. The OCaml getters now return rows kept for the last call, since one call can now stabilize more than once.

## How it is checked

`scripts/check_late_rows.py` replays the four programs of `scripts/check_cpp_live.py` in the Python streaming backend: the five `many_stocks` seeds, `market_beta`, `live_ops` and `extra_ops`. Each row is delayed by a random amount up to the lateness before it arrives, for a lateness of 250 ms and of 2 s. Rows with one time share a delay. It requires:

1. the same output as pandas;
2. the same rows, bit for bit, as the run in time order, each on the push that a model of the buffer says lets in the row that produced it. The model is a dozen lines in the check, written apart from the runtime;
3. that a row 1 ns later than the lateness is refused and changes nothing;
4. that `set_lateness` is refused after a push and when negative, that nothing is held outside live mode, that `advance` and `flush` let held rows in, and that a row before one already let in is refused.

With a 2 s lateness, 62% to 71% of the rows of `many_stocks`, `live_ops` and `extra_ops` arrive after a row stamped later than themselves (13% to 29% with 250 ms); `market_beta` has fewer, 127 of 1,592. All 168,974 feature rows across the eight programs and both lateness values pass.

`scripts/check_cpp_live.py`, `scripts/check_rust_live.py` and `scripts/check_ocaml_live.py` replay the same late orders through their engines. Every row must match pandas and come out on the same push as in the Python engine: 168,974 rows in C++ and in Rust, and 118,836 in OCaml, whose check has no `extra_ops`. Their API checks cover the refusals and an `advance` over held rows.

On the 200 stocks of 30 January 2020 (`--only-real-day`), the whole day is replayed again with each row delayed by up to 2 s. Of 529,667 rows, 419,507 arrive after a row stamped later. All 26,856,582 feature rows match pandas in C++, Rust and OCaml. The first 20,000 rows, with the same delays, give 221,446 rows that match the Python engine push for push. The held rows cost little: on one run each, C++ took 2.26 s for the late day against 2.06 s in order, Rust 1.56 s against 1.55 s, and OCaml 106.6 s against 102.9 s (all with the harness's draining, so not the compute-only figures of docs/49).

## Planted bugs

There are 24 new bugs: 8 in the Python buffer, 6 in C++ (3 in the runtime, 3 in the generator), 5 in Rust (2 and 3) and 5 in OCaml (2 and 3). Among them: a held row let in one step late, a row 1 ns too late taken, the floor ignoring rows `advance` let in, `flush` or `advance` leaving rows held, the latest row never moving, rows held outside live mode, each held row clearing the output of the ones before it in the same push, and an OCaml heap that forgets a child. Bugs in `runtime/hto_rt_stream.py` and `hitherto/emit_stream.py` now also go to `scripts/check_late_rows.py`; the C++, Rust and OCaml live checks already replay the late orders. All 24 are caught. Four more, one per engine, let rows with equal times in in the reverse of the order they came; none was caught, for the reason under Limits, and they were dropped. That makes 701 in all; on the full run (`planted_bugs.py --jobs 8`) all 677 that could run were caught, and the other 24 need a day exported from an ITCH tape, as before.

## Limits

- The lateness is in event time. Held rows wait for later rows, not for a wall clock, so on a quiet feed they wait until a later row, `advance` or `flush`. A caller that wants rows out by a deadline calls `advance` from its own clock.
- A row later than the lateness is refused, not merged in with a correction to rows already released. What to do with it (drop it, log it) is the caller's choice.
- Rows with equal times go in in the order they came. No output here depends on that order: each stream, and each symbol of a panel, needs strictly increasing times, and rows at one time do not move the watermark. So the planted bugs that reversed it could not be caught, and were dropped.
- The lateness is fixed once a row is pushed.
- The C++ stream-only engine (programs of plain streams that need no watermark) has no live mode and no lateness.

## Version 0.12.0

Version 0.12.0 covers this: `set_lateness` in the Python streaming, C++, Rust and OCaml live engines, `scripts/check_late_rows.py` and its CI step, the late replays in the C++, Rust and OCaml live checks, and 24 planted bugs.
