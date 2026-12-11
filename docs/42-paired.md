# 42. Two series over one window: `paired`

`paired(a, b, w, MODE, HOW)` gives, at each row, the covariance, the correlation or the beta of a against b over a window of width w. HOW is `cov`, `corr` or `beta`, MODE is `trailing` or `centred` as in `rolling`, and a sixth argument, a whole number n, makes the result missing unless the window holds at least n pairs. It is the first function that reads two series inside one window. Until now a beta to the market had to be written by hand outside the language, where nothing checked it.

```
let beta = paired(ret, index_ret, 60min, trailing, beta, 30)

feature exposure = beta
feature residual = ret - beta * index_ret
```

`examples/market_beta.hto` is this program in full: each stock's beta and correlation to the index over the last hour, and the part of its last minute's return the market does not explain.

## The rules

**The lag** is the later of the two lags, as for arithmetic, and a centred window adds half its width, as `rolling` does. On a bar grid it adds the whole bars that fit in half the width. A beta of a stock against a series that reads one second ahead is refused in a feature, with the cause pointing at the read ahead and not at `paired`.

**The grids** of a and b must be the same, as for arithmetic. A beta of an event stream against a bar stream is an error, since which rows meet would depend on how often each side happened to tick.

**The rows** of the result are the rows of a and b together. A pair is a row where both have a value. On a bar grid this is what one wants. On event streams two trades rarely share a timestamp to the nanosecond, so `paired` of two raw event streams has rows but almost no pairs, and gives missing values. The answer is to put one on the other's clock first, with `asof`, as `market_beta.hto` does with a one-minute clock. The README says this beside the function.

**Missing** comes from four places. A window with fewer than two pairs, or fewer than n with a minimum count. A pair with an infinite value. A correlation where either side is constant over the window, and a beta where b is, since both divide by a spread of zero. A covariance of a constant side is zero.

**Panels** work as everywhere else: `paired` of a panel and a stream pairs each symbol with the stream, and of two panels pairs them symbol by symbol over every symbol either has.

## The arithmetic

A trailing window is worked out from its own rows, as `rolling` is since docs/41. Time is cut into blocks of the window's width, counted from the epoch. Inside each block, the co-moments of the pairs are kept going forward from its start and backward from its end, each about a value of its own so that prices near 10,000 do not lose the digits that matter. The window's two parts are joined by Chan's rule for co-moments: the two parts' co-moments, plus the product of the gaps between their means times n1 n2 / n. A window's value then depends on its own pairs and nothing else, so changing data before the window cannot move it in the last bit.

A correlation of exactly two pairs is exactly 1 or -1. Two points lie on a line, and rounding would otherwise give 0.9999999999999998 in one run and 1.0 in another, which the random programs of `diff_emit.py` found. Any other correlation is held between -1 and 1.

A centred window uses pandas' rolling sums about one shift for the whole series, as a centred `rolling` does, so its last bits carry rounding from earlier rows.

## How it is checked

- **Both checkers.** The OCaml and Python checkers agree on the lag, the grid, every error and every hint, on the random programs of `diff_check.py`, which now write `paired` with every mode, every HOW and minimum counts, and on fixed programs with a number where a series goes, `mean` where HOW goes, a width of zero and a series where the width goes. Expect tests in `test/test_check.ml` and `test/test_emit.ml` record the exact text.
- **Both generators.** `diff_gen.py` requires the two generators to write the same Python, character for character, and its list of forms that must appear now includes `hto_rt.paired(`, a centred one and a minimum count.
- **Against a reference.** `scripts/eval_ref.py` works `paired` out by brute force: for each row it lists the pairs in its window and adds their deviations from their mean with `math.fsum`. `diff_emit.py` compares the generated code with it on random data, within 1e-6 relative, for a fixed program of ten `paired` outputs written once for each HOW (trailing, centred, with and without minimum counts, a series paired with itself, a pair nested inside another, a minimum count larger than any window can hold) and for a panel program. The changed-future test runs on all of them: rows known by the cut stay identical, and the labels that read ahead show their leak.
- **Infinite values.** A separate check in `diff_emit.py` puts +inf and -inf in the data and requires every trailing window to agree with the reference, infinite and missing values exactly and the rest within 1e-6 relative: missing wherever a pair holds an infinite value.
- **The streaming backend** computes `paired` from the pairs in each window with `math.fsum`, and `check_stream_backend.py` requires it to match pandas row for row on event and panel programs.
- **Planted bugs.** Thirteen were added for `paired`: a centred window that adds nothing to the lag, the lag of the first side only, two grids accepted, the Python checker's lag and its message, the generators dropping the minimum count or reaching only as far as the first side, a beta divided by the wrong spread, Chan's rule without the gap between the means, the rows of the first side only, a minimum count ignored, a centred window worked out as a trailing one, and an infinite value that leaves the rest of its block missing.

## On a real day

`scripts/check_beta_real_day.py` runs `market_beta.hto` on the 200 NASDAQ stocks of 30 January 2020 and checks it three ways.

- By hand, with pandas' own resample and its rolling `cov`, `var` and `corr` on one regular grid, which share nothing with `hto_rt.paired` but pandas: 131,457 beta and correlation values agree within 3.3e-13 relative (131,070 before docs/44 corrected the hand version, which had no row one minute after a stock's last price), and are missing at the same rows.
- The day changed after each of six cut times, with prices moved, rows dropped, a quarter of the stocks stopping at the cut and the index changed: 655,119 feature rows at or before the cuts stayed identical to the bit, and the label showed its leak at all six.
- A run on the whole day takes 1.16 to 1.26 seconds, on one machine (an Apple M5 Pro, three runs).

The betas themselves say something about high-frequency data. Over the last hour of the day, the 40 most traded stocks have a median beta of 0.763 to the index with one-minute returns, and 0.097 with one-second returns, from the same program with every `1min` changed to `1s`. This is the Epps effect: a stock that trades a few times a minute has a price that lags the market's by seconds, so over one second its return has not yet caught up with the index's, and the beta falls towards zero. The 40 least traded stocks, with at most 49 trades in the day, have a median beta of 0.000 at either frequency, since a carried price gives a return of zero in almost every minute. That is why the example uses one-minute returns, and why its comment says so.

## What this does not show

- The Polars and OCaml backends refuse a program with `paired`, at the place it is called, with a message saying to use the pandas backend. The Rust and C++ backends compile it and match pandas to the bit on trailing windows, including all 301,412 output rows of `market_beta.hto` on the real day (docs/43, `scripts/bench_market_beta_real_day.py`).
- A centred `paired` carries pandas' rounding from earlier rows, as a centred `rolling` does.
- A beta is only as good as the clock its two sides are put on. The checker cannot tell a beta on one-second returns from one on one-minute returns, and the first is mostly the Epps effect.
- One real day of one exchange.

## Version 0.8.0

Version 0.8.0 covers this, the trailing windows worked out from their own rows in pandas (docs/41) and in Rust and C++ (docs/43), and `paired` in the streaming, Rust and C++ backends.
