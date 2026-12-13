# 37. A C++20 backend and a bridge to itchbook

`hitherto --backend cpp file.hto` compiles a checked program to one C++20 header. It goes through the same SSA IR as the Rust and OCaml backends (`hitherto/ir.py`) and targets `runtime/hto_rt.hpp`, which uses the standard library and nothing else.

## What the header holds

`struct Output` and `inline Output run(...)` run the whole program in batch: streams, panels, universes, `across`, `top`, `present`, `Bitemporal` with `as_of` and `latest_revision`, the math and conditional intrinsics, and labels.

When every feature is causal and built from streams and numbers, the header also has `class StreamEngine`. It takes one event at a time through `push_<input>(ts, value)`, ends with `flush()`, and after each call `<feature>()` holds the rows that call produced. Every node of the graph owns a buffer that is cleared and refilled on each push, so a tick allocates nothing once the buffers have grown. Causal panel and universe programs also emit `class StreamEngine` with live watermark propagation, releasing `top` and `across` bars before `flush()`; see `docs/46-live-panels-in-cpp.md`.

A program that reads the future is refused before any C++ is written, with the same message the pandas backend gives.

## How it is checked

`scripts/check_cpp_backend.py` compiles everything with `-std=c++20 -O3 -Wall -Wextra -Werror`, so a warning fails it.

1. All six `examples/leak_*.hto` programs are refused by both the C++ and the pandas backend, with the same text. The check fails if either backend accepts one, or if the number of leak programs is not six.
2. `examples/pipeline_fill.hto` on invented data: the batch `run` and the `StreamEngine`, fed tick by tick, are compared with pandas on every row, timestamp and missing value, within a relative difference of 1e-9.
3. The changed future, run natively: the inputs are changed after a cut time and every feature row at or before the cut must be identical to the bit.
4. `examples/many_stocks.hto` on six invented stocks: all seven panel outputs against pandas, symbol by symbol.
5. A small bitemporal program with `log`, `abs`, `clip`, `gt` and `where`, with the values worked out by hand.

## The bridge to itchbook

`scripts/bench_cpp_itchbook.py` links `itchbook::book::FastBook` and `itchbook::tape::TapeBuilder` (from `../itchbook`) into the `StreamEngine` that `pipeline_fill.hto` compiles to. Each execution on the tape becomes two events: `mid`, the midpoint of the best bid and ask before the execution, and `flow`, the signed size of the execution.

The book is driven by an invented workload, not by a real ITCH file. Each of 250,000 cycles adds one bid and one ask around a centre price that moves by at most one tick, executes one of them in full and deletes the other, 2 to 10 ms after the last cycle. Five levels of depth rest $20 away on each side so that the best bid and ask are always the orders of the current cycle.

Four things were fixed before the numbers below were taken:

- The pandas comparison never ran. `pd.DatetimeIndex(..., unit="ns")` is not accepted by pandas 3.0, so the script stopped after the timing.
- The resting depth was placed one tick from the centre, so once the centre had moved a few ticks the new bids sat above the resting asks and the book was crossed. The depth now rests $20 away, the bridge counts records where the best bid is not below the best ask, and the run fails if there is one.
- The timed region included building the `FastBook`, which allocates 65,536 symbol books and the order index. At 1,000 cycles that alone made the bridge look like 187 ns per message. The book is now built before the clock starts.
- The parity check could pass on a column of zeros. It now requires more than half the rows to be non-zero, and a copy of the script that scales the C++ momentum by 1 + 1e-7 fails it.

An earlier run on the Mac was reported to time out. That was not reproduced: at the default size the whole script takes 3.6 seconds here, compile included.

## Numbers

One run of the script at its default size (best of three timed passes inside it), on a Linux machine with 4 virtual cores, `g++` 11.4 with `-O3`, Python 3.13 and pandas 3.0.6.

| What | Count | Best time | Per unit |
| --- | ---: | ---: | ---: |
| FastBook, TapeBuilder and StreamEngine together | 1,000,010 book messages, 500,000 events | 0.0271 s | 27.1 ns per book message (36.9M messages/s) |
| StreamEngine alone, on the same events | 500,000 events | 0.0114 s | 22.8 ns per event (43.8M events/s) |

| Feature | Rows | Non-zero rows | Missing-value differences | Largest relative difference |
| --- | ---: | ---: | ---: | ---: |
| `imbalance` | 1,502 | 1,499 | 0 | 0 (identical to the bit) |
| `momentum` | 1,503 | 1,501 | 0 | 1.41e-15 |

### On an Apple M5 Pro

Five runs of the script at its default size on an Apple M5 Pro (18 cores, 48 GB, macOS 27.2.1), Apple clang 21.0.0 with `-O3 -ffp-contract=off`, Python 3.13.18 and pandas 3.1.2. Each run reports the best of its three timed passes; the table gives the median of the five and the range.

| What | Median per unit | Range over five runs |
| --- | ---: | ---: |
| FastBook, TapeBuilder and StreamEngine together | 20.6 ns per book message (48.5M messages/s) | 19.5 to 26.4 ns |
| StreamEngine alone, on the same events | 25.6 ns per event (39.1M events/s) | 24.3 to 34.0 ns |

In both rows the slowest of the five was the first run. On all five, `imbalance` (1,502 rows) and `momentum` (1,503 rows) were identical to pandas to the bit. The Linux run above had `momentum` off by 1.41e-15; it used an older runtime, from before trailing spreads were worked out from each window's own rows (docs/41), and pandas 3.0.6. Which of the two changes removed the difference was not checked.

## What this does not show

- The workload is invented. It is one symbol with a two-order book, and it is not a replay of NASDAQ TotalView-ITCH. Real days through `itchbook`'s parser, all eight of them, are in docs/52.
- The times are from two machines, each with one compiler. The Mac runs are the newer ones, so the two tables also differ in runtime and pandas version, not only in hardware.
- `momentum` was identical to pandas on the Mac, but only on this workload. Elsewhere the runtime's spreads can differ from pandas' in the last bits (docs/41).
- The mid is known only at executions, as on the real tapes.
- The C++ runtime is tested, not proven. The Lean proof in `proofs/HithertoSoundness.lean` covers the core lag calculus and bitemporal `as_of`, not any generated code.
