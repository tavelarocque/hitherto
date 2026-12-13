# 49. Live `top` and `across` in the Rust backend

The Rust backend (`--backend rust`) ran in batch only. It now also emits a live `StreamEngine` for every causal program, of streams, panels and universes alike. Like the C++20 engine of docs/46, it carries a watermark through every operator and releases each `top` and `across` bar as soon as every input has reached it. Its rows match pandas, and they come out on the same push as in `runtime/hto_rt_stream.py`.

## What was built

- `runtime/hto_rt.rs` has a new module, `hto_rt::live`, ported operator by operator from `hto_rt::live` in `runtime/hto_rt.hpp`. It includes the online operators those build on (trailing `rolling` from each window's own rows, trailing `paired`, `ewm`, expanding `zscore` and `minmax`). The float operations run in the same order as in C++, so the two engines give the same bits: on every replay below, and on the real day, the C++ and Rust output files were byte for byte the same.
- `hitherto/emit_rust.py` emits `pub struct StreamEngine` after `run(...)` whenever the causal program fits the live operators. The rules are those of the C++ live engine: trailing windows, backward `asof`, expanding `zscore` and `minmax`, and `clip` and `where` with number bounds and branches. A program that does not fit still has `run(...)`.
- Rust has one engine for streams and panels. C++ keeps a separate stream-only engine for its single-stream latency; Rust has no such engine to keep.

## API

```rust
let mut eng = many_stocks::StreamEngine::new(true);   // live mode; number inputs come first
let aapl = eng.intern("AAPL");
eng.push_mid(aapl, ts, 101.25)?;                      // panel input by symbol id
eng.push_flow_by_name("MSFT", ts, 300.0)?;            // or by name
eng.push_index(ts, 9_270.5)?;                         // stream input
for row in eng.relative() {                           // rows released by the last call
    println!("{} {} {}", eng.symbol_name(row.sym), row.ts, row.value);
}
eng.advance(ts_next)?;                                // an explicit watermark
eng.flush();                                          // close every open bar
```

- `StreamEngine::new(<numbers>, is_live)`, `set_live`, `live`.
- `intern(&str) -> SymId`, `symbol_name(SymId) -> &str`, `symbols()`, `max_ts()`.
- `push_<stream>(ts, value)`, `push_<panel>(sym, ts, value)` and `push_<panel>_by_name(&str, ts, value)`, `push_<universe>(sym, ts)` and `push_<universe>_by_name(&str, ts)`. Each returns `Result<(), String>`. In live mode a row earlier than the clock is refused. A push or `advance` after `flush` is refused.
- One getter per feature: a `&Vec<PanelEvent>` (`sym`, `ts`, `value`) for a panel feature and a `&Vec<Event>` (`ts`, `value`) for a stream feature. It holds the rows released by the last call. A feature named like one of the engine's methods (`flush`, `live`, `push_...`) gets an `r_` in front of its getter.

In live mode a push later than the clock first moves the watermark to the previous clock and keeps what that releases, then takes the row, as in docs/46.

## How it was checked

`scripts/check_rust_live.py` builds the four programs of `scripts/check_cpp_live.py` with `rustc -O`: `examples/many_stocks.hto`, `examples/market_beta.hto`, `live_ops` and `extra_ops`. It replays the same event logs in live mode, and the comparisons are check_cpp_live's own:

- every row matches pandas within 1e-9 relative, with the same timestamps and missing values;
- every row comes out on the same push as in the Python streaming backend;
- no row is stamped after the clock, and no cross-sectional row comes out before the watermark reaches it.

The binary also checks the API: an out-of-order push is refused, an `advance` to a bar boundary releases `present` and `top`, and a push or `advance` after `flush` is refused.

On the invented data, as in C++:

| Program | Feature rows | Released before flush |
| --- | ---: | ---: |
| `many_stocks`, seeds 7 to 10 | 38,796 | `relative` 98.9%, `strength` 99.3%, `vs_market` 98.9%; median lag 0.20 s |
| `many_stocks`, seed 11 (times snapped to 100 ms) | 9,586 | |
| `market_beta` | 1,692 | 92.6% |
| `live_ops` | 9,356 | |
| `extra_ops` | 25,057 | |

On the 200 stocks of 30 January 2020 (`--only-real-day`, 529,667 input rows, rustc 1.100.1 `-O` on an Apple M-series Mac):

- All 26,856,582 feature rows match pandas within 1e-9 relative.
- Every cross-sectional row comes out before the end of the day, with a median lag of 0.22 s and a 95th percentile of 1.09 s.
- The first 20,000 real input rows give 221,446 feature rows that match the Python streaming backend push for push.
- Compute only, best of three: 1.13 s, which is 2,134.9 ns per event with symbols interned beforehand and 2,147.2 ns looking each one up by name. In the same run, on the same machine, the C++20 engine (Apple Clang 21.0.0 `-O2 -ffp-contract=off`) took 1.42 s, 2,680.6 ns per event interned.

## A gap in the C++ check, closed

The planted bugs found a gap that the C++ check shared. Nothing in the live programs read `bar(..., at_start)` of a plain input stream through an operator that waits on its watermark. So a bar that passed on the end of its last bar instead of the start went unseen, in C++ as in Rust. `live_ops` now has `idx_start = shift(bar(index, 1s, last, at_start), 1s) - shift(bar(index, 1s, first), 1s)`. Its right side brings a row one bar early, and that row has to wait for the left side's watermark before it can go out alone. Both the Rust and the C++ forms of that bug are now caught.

## Names

A number input called `live` broke both engines: the constructor's own flag was also called `live`. The flag is now `is_live_`. No user name ends in an underscore, since both generators rename such names. `scripts/check_names.py` now also makes every name a number input.

## Planted bugs

There are 18 new bugs: 14 in the Rust live runtime, 3 in the engine the Rust generator writes, and the start-of-bar watermark bug in C++. Bugs in `runtime/hto_rt.rs` and `hitherto/emit_rust.py` now also go to `scripts/check_rust_live.py`. That makes 677 in all; on the full run (`planted_bugs.py --jobs 8`) all 653 that could run were caught, and the other 24 need a day exported from an ITCH tape, as before. One more was tried and dropped because no caller can see it: a universe push recording the latest time, which only moves where `flush` extends panel bars when a universe outlasts every panel and stream.

## Limits

- As in C++, live mode needs rows in time order across all inputs, and refuses a late row rather than holding it. (Since docs/50, `set_lateness` holds rows up to a lateness.)
- Centred `rolling` and `paired`, `ever`, `as_of`, `latest_revision`, and `clip` or `where` with a stream or panel bound or branch run in `run(...)` only.
- The Rust and C++ engines were checked against each other byte for byte while this was built, but the check in the repository compares each with pandas and the Python streaming backend, not with each other.

## Version 0.11.0

Version 0.11.0 covers this: the live Rust engine, the `idx_start` feature added to the C++ check, the constructor flag renamed to `is_live_` in both C++ and Rust, number inputs in `scripts/check_names.py`, and 18 planted bugs.
