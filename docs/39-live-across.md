# 39. Live `top` and `across` in the streaming backend

The Python streaming backend (`--backend stream`) now releases each bar of `top` and `across` as soon as every symbol's value for it is known, instead of at the end of the stream. On invented panels of six stocks, 99% of the rows of `relative`, `strength` and `vs_market` come out before the end, a median 0.20 s after the bar closes, and every row still matches pandas.

## The watermark

`across` at bar t needs every member's value at t. A quiet stock's bar closes when its next row arrives, so without more information the program cannot tell when the group is complete. A watermark W supplies it: a promise that every row stamped at or before W has arrived.

In live mode (`engine.live = True`, and always in `replay`) rows must be pushed in time order across all inputs. Each row later than the last one is then a watermark for the last one, and the engine passes it to every input with `advance`. Rows that share a timestamp do not move it, because another input may still have a row at that time.

## How each operator passes it on

Every operator now passes on a watermark that it can vouch for, never more:

| Operator | What it does with W | Watermark it passes on |
| --- | --- | --- |
| `bar` on a stream | closes the open bar if it ends at or before W | the end of the last bar it emitted, since empty bars in a gap appear only when the next row comes |
| `bar` on a panel | the same, then emits the empty bars of a quiet symbol up to W, as the batch runtime runs a panel's bars on to the end of the sample | W |
| `shift(s, d)` | nothing | W plus d |
| trailing `rolling`, `ewm`, expanding `zscore` and `minmax`, arithmetic with a number | nothing | W |
| centred `rolling` | emits each value whose window has closed | W minus half the width |
| `a + b` and the other combinations, `asof`, `fill(s, b)`, `where` | emits every row up to the smaller of the two sides' watermarks | that smaller watermark |
| a panel operator | runs the step for each symbol | the smallest of the symbols' watermarks and the bound for symbols not seen yet (W, moved as the operator moves time) |
| `present` | nothing | W |
| `top`, `across` | releases every bar at or before the watermark of the panel and of the universe | the smaller of the two |

Two rules carry the weight. A row from one symbol is not a watermark for the panel, so a panel's watermark moves only through `advance`. And a symbol with no watermark yet holds its panel back, which can delay a bar but never release one early.

## How it is checked

`scripts/check_stream_live.py` pushes `examples/many_stocks.hto`'s inputs one row at a time on four invented panels where symbols start late, stop early and trade rarely, and requires:

1. the same output as pandas, symbol by symbol and row by row;
2. no feature row stamped after the clock, and no row of `relative`, `strength` or `vs_market` released before the watermark reached it;
3. more than 90% of those rows released before the end.

| Feature | Rows over 4 panels | Released before the end | Lag, median | Lag, 95th percentile |
| --- | ---: | ---: | ---: | ---: |
| `relative` | 6,477 | 98.9% | 0.20 s | 0.88 s |
| `strength` | 6,444 | 99.3% | 0.20 s | 0.88 s |
| `vs_market` | 6,477 | 98.9% | 0.20 s | 0.88 s |

The lag is the time between the end of a bar and the first pushed row that lets it go; it depends on how often rows arrive.

Two planted bugs show the check can fail: letting `across` run 2 s past its watermark, and letting a panel's empty bars run 1 s past it. Both make the output differ from pandas. Every earlier streaming check (`check_stream_backend.py`, the math, conditional, function, bitemporal and OCaml self-checks) still passes with live mode on.

## What this does not show

- It covers the Python streaming backend only. The OCaml `Incremental` and C++ engines still release `top` and `across` at `flush`.
- Live mode costs time: 82 microseconds a row against 23 with six symbols, and the cost grows with the number of symbols, since each new timestamp visits every symbol's operators.
- Rows must arrive in time order. Real feeds with late rows need a tolerance and a rule for what arrives after its watermark; neither is built. (Since docs/50, `set_lateness` gives both.)
- The data is invented and small; the real 200-stock day has not been streamed.
