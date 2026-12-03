# 38. Panels in the OCaml Incremental backend, and version 0.7.0

`hitherto --backend ocaml` now compiles programs over many stocks: `Panel` and `Universe` inputs, `present`, `top`, `across`, and every per-symbol operator. `examples/many_stocks.hto` compiles and runs on Jane Street's `Incremental`.

## One step per operator

Each operator in `runtime/hto_rt_incr.ml` is now written once as a step function: its state lives in a closure, a batch of rows goes in and a batch of rows comes out. `bar_step`, `rolling_step`, `binop_step`, `asof_step` and the rest have the same bodies the stream operators had before. They were moved by a script rather than retyped, and the generated code for a stream program is unchanged except that it now records the latest timestamp pushed.

A stream operator is one of those steps inside one `Incr.t` node, as before. A panel operator is one `Incr.t` node holding a table of steps, one per symbol, each made when that symbol's first row arrives. The node keeps the empty-batch cutoff, so a stabilization that produces no rows for a panel stops there.

## The panel layer

The panel operators follow `runtime/hto_rt_stream.py`, the Python streaming backend, which already matched pandas on panels.

- `panel_each` runs a unary step per symbol, one row at a time.
- `panel_pair` matches two panels by symbol. A symbol that only one side has meets no rows on the other.
- `panel_stream_pair` puts a stream beside a panel. For arithmetic a symbol sees the stream from its own first row on, so a stock that turns up later is not handed earlier rows that exist only because it turns up. For `asof` and `fill` the stream is only looked up and the symbol sees all of it. The stream's history is kept so that a symbol arriving late can be given what it is entitled to.
- A panel's bars run on to the bar that holds the end of the sample, as in the batch runtime, so having a bar does not say the symbol has a later row. The end of the sample is the latest timestamp pushed.
- `present` turns a panel into a universe as rows arrive. `top` and `across` hold their bars and release them at `flush`.

## How it is checked

`scripts/check_ocaml_panels.py` builds a dune project with the generated modules and the runtime, replays invented data one row at a time in the order the Python streaming engine uses, and compares every feature row, symbol by symbol, with the pandas backend and with the Python streaming backend.

The invented panel has six symbols: two start late, two stop early and one trades rarely, beside an index stream. `pipeline_fill.hto` is replayed too, because the stream operators were rewritten.

On the Mac (Apple Silicon, `core` and `incremental` v0.17, `dune build --profile release`) the first build compiled and the check passed:

| Program | Rows pushed | Feature rows compared | Result |
| --- | ---: | ---: | --- |
| `many_stocks.hto`, 6 features | 2,446 | 9,944 | matches pandas within 1e-9 relative, no timestamp or missing-value differences |
| `pipeline_fill.hto`, 2 features | 1,900 | 701 | the same |

`--selftest` runs the same comparison on the Python streaming backend's output, so the script can be checked without OCaml. Dropping one row or changing one value by 1e-6 makes it fail.

## What this does not show

- `top` and `across` are not live. Their results come out at `flush`, as in the Python streaming backend when it is replayed. Making them live needs a watermark, carried through every operator, that says time has passed.
- The panel check uses invented data, a few thousand rows. It has not been run on the 200-stock ITCH day.
- The history kept for a stream beside a panel grows through the day.
- The 0.0174 s for 2,446 rows is one run on a small input, not a benchmark.

Version 0.7.0 covers this and the C++20 backend in `docs/37-cpp-backend-and-itchbook-bridge.md`.
