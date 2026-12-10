# 41. Rolling windows worked out from their own rows

A trailing `rolling(s, w, trailing, sum)`, `mean` or `std` in the pandas backend now gives each window a value worked out from the rows inside it and from nothing else. Before, it was pandas' own rolling sum, which adds each row as it enters and takes it off again as it leaves, so the rounding of every step stays in the running total. The value at 15:00 then depended, in its last bits, on every row since the start of the data.

That mattered in two places. In k-fold cross-validation (docs/40), training rows after a test fold moved by up to 3.4e-11 when the fold's data changed, although they read none of it, and a value that is exactly zero in one run could come out as 1e-13 in another, enough to break a tie in a rank. And a live engine started at 10:00 could not agree to the bit with one started at 09:30.

## How

Time is cut into blocks as long as the window, on whole multiples of the width counted from the epoch. A window (t − w, t] then covers the end of one block and the start of the next. Running totals are kept inside each block, forward from its start and backward from its end, and never across a block's edge. The window's sum is the backward total of the earlier block from t − w on, plus the forward total of its own block up to t: two totals, each made only of rows inside the window. The running totals inside a block are pandas' grouped cumulative sums, so the work stays in compiled code.

A spread needs more care, since a sum of squares of prices near 10,000 loses the digits that matter. Each part is added up about a value of its own (the first value of the block going forward, the last going backward, both rows of that part whenever it has any), and the two parts are joined by Chan's rule for means and sums of squares, with the gap between the parts' means taken as the gap between their two shifts plus the gap between their offsets.

`hto_rt.rolling_sum`, `rolling_mean` and `rolling_std` take the pandas rolling object the generated code already builds, so the generated code changes only by the name around it, in both generators. A mean over a window whose values are all equal is that value exactly, as a bar's and the streaming backend's are. Centred windows are left to pandas.

## How it is checked

- Against an exact reference (Python's `math.fsum` over each window, which is what the streaming backend computes) on 40 random irregular series with missing values, levels from 0 to 10,000 and spreads from 1e-4 to 50, at widths 1s to 60s: sums and means within 2.1e-13 of the exact value, relative (a result near zero is measured against a floor of 1e-12 times the level of the values). On the hardest case, a level of 10,000 and a spread of 1e-4, the standard deviation is within 7.9e-11 of the exact one where pandas' own is 6.3e-6 off.
- Locality: changing the first 2,000 of 5,000 rows leaves every later window that does not reach them identical to the bit. With pandas' own rolling the same windows change.
- `scripts/check_purged_cv.py` now requires kept training rows to match to the bit in k-fold as well as walk-forward, and they do: the largest move is 0 on all seven program and scheme pairs.
- Against the streaming backend, on `pipeline.hto` 578 of 701 feature values are now identical to the bit (407 before), and on `many_stocks.hto` 9,669 of 9,944 (9,394 before); the rest differ by at most 2.0e-15 relative, because the streaming backend rounds each window's sum once and this adds two rounded totals.
- The streaming, Polars, math, conditional, function, bitemporal, IR and Rust checks and `check_stream_live.py` still pass.

## Infinite values

The first version of this added every value into the running totals, so one +inf or -inf in a block made every later window of that block missing, including windows it had already left, where pandas' own rolling gives a number. And the masks that make a constant window's mean exactly its value, and its spread exactly zero, used pandas' rolling `max` and `min`, which pass over infinite values, so a window of 5, 5 and +inf counted as constant. `diff_emit.py` set infinite values aside, so neither showed; `paired`, which reuses this arithmetic, brought them to light.

Now the totals hold finite values only, and each window keeps two more counts, of +inf and of -inf, by the same two-part scheme. A sum or a mean with infinities of one sign is that infinity, with both signs missing; a spread with any infinity is missing, except zero for a window holding two or more of one infinity and nothing else; the constant masks apply only to a window with no infinity; and a minimum count counts infinite values as present. `check_infinite_windows` in `diff_emit.py` now puts +inf and -inf in random series and requires every trailing sum, mean and spread, and every `paired`, to agree with the reference interpreter, infinite and missing values exactly and the rest within 1e-6 relative, and a planted bug that lets an infinite value back into the totals is caught.

## Cost

On the 200-stock day of 30 January 2020, `many_stocks.hto` runs in 3.6 to 3.8 seconds against 2.5 with pandas' own rolling (one machine, the Linux workspace, three runs). On two million rows a 30-minute rolling sum takes 0.23 s against pandas' 0.03 s.

## What this does not show

- The Polars, Rust, C++ and OCaml backends keep their own rolling arithmetic and are compared with pandas within tolerance, not to the bit.
- Centred windows are still pandas' own.
- The two generated programs and the OCaml compiler's expect tests change with this; `dune test` on a machine with OCaml shows the new expected text.
