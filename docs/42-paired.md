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

## Polars and OCaml Incremental

Both remaining backends now compile `paired` (`NOT_YET` in `hitherto/support.py` is empty).

- **Polars (`hitherto/emit_polars.py`, `runtime/hto_rt_polars.py`).** Compiles trailing and centred `paired` (`cov`, `corr`, `beta`, with or without a minimum count) across stream/stream, panel/stream, stream/panel and panel/panel. Trailing windows outer-join the two series with Polars, cut time into epoch-aligned blocks of width `w`, accumulate shifted per-block forward and backward totals with `cum_sum().over("label")`, join parts by Chan's rule, detect constant windows with `rolling_min_by` and `rolling_max_by`, and mask windows holding a paired infinity. Centred windows scan each window `(t - w/2, t + w/2]` with shifted `math.fsum`. `scripts/check_polars_backend.py` checks 18,121 `paired` output rows against pandas within 1e-9 relative (identical timestamps and missing-value masks), covering all three HOWs, trailing and centred windows, minimum counts (a count of 1 included, which is taken as 2), constant windows, paired and unpaired infinities (on either side, beside a constant other side, and in the first row of a centred window), two-pair exact `+1` and `-1` correlations, level 10,000 with spread 1e-4 and prefix-mutation invariance, panel/stream, stream/panel, panel/panel, and `examples/market_beta.hto` and `examples/market_beta_lagged.hto` on invented data. On the real 200-stock day (30 January 2020, pandas 3.1.2 and polars 2.2.0, `scripts/check_beta_real_day_backends.py`), `examples/market_beta.hto` matches pandas on all 226,059 feature rows (200,610 non-missing) with 0 timestamp differences, 0 missing-value differences and max relative difference 3.21e-11, in 1.42 s against 0.70 s for pandas, best of three; `examples/market_beta_lagged.hto` matches on all 150,906 feature rows (138,598 non-missing) with 0 missing-value differences and max relative difference 3.21e-11, in 1.55 s.
- **OCaml Incremental (`hitherto/emit_ocaml.py`, `runtime/hto_rt_incr.ml`).** Compiles trailing `paired` via `paired_step`, which aligns two streams with two queues and evaluates the trailing window queue with shifted two-pass Neumaier sums, lifted over panels by `panel_pair` and `panel_stream_pair`. As with centred `rolling`, centred `paired` in a feature is refused with a clear message (`OCaml Incremental backend only supports causal trailing paired windows`), while labels are dropped before code generation. `scripts/check_ocaml_backend.py` checks code generation, the CLI and centred refusal. `scripts/check_ocaml_panels.py` compiles and replays `examples/market_beta.hto`, `examples/market_beta_lagged.hto`, stream `paired` (level 10,000 with spread 1e-4, constant windows, paired and unpaired infinities, and exact two-pair `+1` and `-1` correlations) and panel/panel plus stream/panel programs with `dune build --profile release`, matching pandas within 1e-9 relative on all 12,161 `paired` feature rows with 0 timestamp or missing-value differences. On the real 200-stock day (306,461 input rows replayed tick by tick, `scripts/check_beta_real_day_backends.py`), `examples/market_beta.hto` matches pandas on all 226,059 feature rows (200,610 non-missing) with 0 timestamp or missing-value differences and max relative difference 2.08e-11, and `examples/market_beta_lagged.hto` on all 150,906 (138,598 non-missing), also within 2.08e-11.
- **Planted bugs.** Fifteen bugs in `scripts/planted_bugs.py`, all caught, on their own and in the full run of all 580 (556 run and caught, 24 needing the single-stock tape). Seven are in `runtime/hto_rt_polars.py`: beta dividing by the first series' spread, Chan's rule without the gap between the means, keeping only the first series' rows, ignoring the minimum count, taking a minimum count of 1 as one pair, a centred window open on the wrong side, and a centred window missing an infinity in its first row. Eight are in `runtime/hto_rt_incr.ml`: beta dividing by the first series' spread, ignoring the minimum count, taking a minimum count of 1 as one pair, keeping only the first series' rows, dropping the two-pair sign rule, keeping a row exactly one width old, looking for an infinity only in the first series, and not clipping a correlation to [-1, 1]. Three of these got past the checks at first and a fourth would have, since the one infinity in the second series always shared a window with one in the first, and no program had a minimum count under 2; the edge rows and programs in both checks were added for them. An infinity changes the answer only when the other side of its window is constant: anywhere else the arithmetic gives a missing value anyway. One more bug, letting Polars' test for a constant window take in the row one width back, changed nothing on 300 invented windows, because the block sums already give exactly zero for a constant window, and is not kept.

## What this does not show

- Polars and OCaml Incremental are checked against pandas within 1e-9 relative rather than to the bit; Rust and C++ match pandas to the bit on trailing windows, including all 301,412 output rows of `market_beta.hto` on the real day (docs/43, `scripts/bench_market_beta_real_day.py`).
- OCaml Incremental compiles causal trailing `paired` only, matching its rule for `rolling`, and refuses centred `paired` in features.
- A centred `paired` carries pandas' rounding from earlier rows, as a centred `rolling` does.
- A beta is only as good as the clock its two sides are put on. The checker cannot tell a beta on one-second returns from one on one-minute returns, and the first is mostly the Epps effect.
- One real day of one exchange.

## Version 0.8.0

Version 0.8.0 covers this, the trailing windows worked out from their own rows in pandas (docs/41) and in Rust and C++ (docs/43), and `paired` in the streaming, Rust and C++ backends.

## Version 0.9.0

Version 0.9.0 adds `paired` in Polars and OCaml Incremental, so every backend compiles it; OCaml takes trailing windows only, as it does for `rolling`. It also adds `examples/market_beta_lagged.hto`, a Dimson beta on the index's previous minute, and docs/44 on why betas of busy stocks fall at high frequency.
