# 51. Eight real days

Every check on 200 real stocks so far used one day, 30 January 2020 (docs/20). Tapes for seven more NASDAQ TotalView-ITCH days were already on disk, read by `itch-trades` from [itchbook](https://github.com/tavelarocque/itchbook): 30 January, 27 March, 30 July, 30 August, 18 October, 30 October and 30 December 2019. Each one is now exported and every real-day check runs on all eight. Nothing in the compiler or the runtimes changed, and nothing failed.

## The days

`scripts/export_panel.py` picks the 200 stocks of each day by its fixed rule: every NASDAQ-listed common stock with an execution that counts towards `flow`, sorted by the number of such executions, taken at evenly spaced places. So each day runs from a stock with one execution to the most traded, and half of each panel trades less than the median candidate. Each export takes about 4 s from the tape.

| Day | Candidates | Least traded | Most traded | Median candidate | Inputs to `many_stocks` |
| --- | ---: | --- | --- | ---: | ---: |
| 2019-01-30 | 2,263 | AHPI, 1 | AMD, 98,999 | 249 | 443,606 |
| 2019-03-27 | 2,264 | AHPI, 1 | AAPL, 54,557 | 300 | 456,625 |
| 2019-07-30 | 2,287 | ARKR, 1 | AAPL, 49,168 | 349 | 426,581 |
| 2019-08-30 | 2,270 | AHPI, 1 | AAPL, 48,611 | 291 | 420,835 |
| 2019-10-18 | 2,282 | APEX, 1 | NFLX, 63,401 | 318 | 473,371 |
| 2019-10-30 | 2,273 | AHPI, 1 | AMD, 51,590 | 328 | 418,027 |
| 2019-12-30 | 2,320 | AMCI, 1 | AAPL, 60,060 | 369 | 394,249 |
| 2020-01-30 | 2,301 | ALGR, 1 | MSFT, 84,125 | 387 | 529,667 |

The panels go to `demo/data/panels/DATE/`, which git ignores, as before.

## What runs on each day

`scripts/diff_panel.py`, `scripts/demo_universe.py` and `scripts/fair_baseline.py` already ran on every exported day, so they needed no change. The other real-day checks took 2020-01-30 only. Each now takes a day:

- `scripts/check_cpp_live.py`, `scripts/check_rust_live.py` and `scripts/check_ocaml_live.py` take `--day DATE`, repeated, or `--day all`;
- `scripts/check_beta_real_day.py` and `scripts/check_beta_real_day_backends.py` take dates, or `all`, as arguments.

With no day given each still runs 2020-01-30, so the commands in the README and in the full suite do what they did. The three that read `itch_inputs.panel_days()` keep only the days in `HITHERTO_PANEL_DAYS` (dates separated by commas) when it is set; `scripts/planted_bugs.py` sets it to 2020-01-30, since its 15 panel bugs take turns and eight days would make the run hours longer.

## Results

On all eight days:

1. **`diff_panel.py`, five ways.** The exporter writes each panel again from the tape and the rule picks the same stocks from a second count; the rows of five stocks and of QQQ equal a second reading of the tape. The compiled `many_stocks` agrees with the hand-written version on all 248,987,682 output rows (about 31 million a day, largest difference 1.03e-11), and with the reference interpreter on nine stretches of four minutes a day. With the day changed after each of ten cuts, all 1,187,939,982 rows known by a cut stayed identical, and the label's leak showed at every cut.
2. **`market_beta` and `market_beta_lagged`, by hand and with the day changed.** Each agrees with pandas' own rolling `cov`, `var` and `corr` within 1.1e-11 relative on every day, and every feature row at or before each of six cuts stayed identical to the bit.
3. **The same two programs in Polars and OCaml Incremental.** 0 missing-value and 0 timestamp differences on every day; the largest relative difference to pandas is 5.9e-10 (Polars, `market_beta_lagged`, 2019-08-30).
4. **The live engines.** C++20, Rust and OCaml replay each whole day push by push, in time order and again with each row delayed by up to 2 s (`set_lateness`, docs/50). Every feature row matches pandas within 1e-9 relative, and on the first 20,000 inputs of each day every row comes out on the same push as in the Python streaming engine, in order and late.

| Day | Feature rows | Out of order with 2 s | Push-for-push rows (first 20,000 inputs) |
| --- | ---: | ---: | ---: |
| 2019-01-30 | 26,573,312 | 342,300 (77%) | 241,406 |
| 2019-03-27 | 26,222,010 | 353,691 (77%) | 387,080 |
| 2019-07-30 | 26,865,336 | 325,378 (76%) | 442,584 |
| 2019-08-30 | 26,549,118 | 324,425 (77%) | 708,082 |
| 2019-10-18 | 26,511,212 | 367,926 (78%) | 528,590 |
| 2019-10-30 | 26,465,812 | 318,111 (76%) | 340,424 |
| 2019-12-30 | 27,083,792 | 295,979 (75%) | 591,620 |
| 2020-01-30 | 26,856,582 | 419,507 (79%) | 221,446 |
| All | 213,127,174 | 2,747,317 | 3,461,232 |

The feature rows and push-for-push rows are the same in C++, Rust and OCaml, in order and late. In all, each live engine checked 426,254,348 full-day rows against pandas (213,127,174 in order, as many again late) and 6,922,464 rows push for push.

## What a list made with hindsight is worth, on eight days

docs/20 and docs/22 measured, on 2020-01-30 alone, what the whole-day list of active stocks knows: a list that names, from the open, every stock that will be active at some point that day. It went with the size of the next five-minute move better than the honest list at the same test (active so far at 20 seconds), but not better than the best of eight honest lists, which on that day was active so far at 5 seconds. `fair_baseline.py` and `demo_universe.py` now give the same figures for every day. Both pass their second counts on every day, and their 2020-01-30 output is unchanged.

| Day | Whole-day list | Best honest list | Gap (resampled 95%) | Gap against so far at 20 | Named early, already on the honest list at 5 |
| --- | ---: | ---: | --- | --- | ---: |
| 2019-01-30 | +0.084 | +0.118 | −0.034 (−0.072 to −0.011) | +0.012 (−0.022 to +0.049) | 89.1% |
| 2019-03-27 | +0.085 | +0.097 | −0.012 (−0.052 to +0.024) | +0.044 (+0.009 to +0.083) | 94.4% |
| 2019-07-30 | −0.004 | +0.067 | −0.070 (−0.107 to −0.032) | +0.004 (−0.023 to +0.034) | 92.1% |
| 2019-08-30 | +0.027 | +0.043 | −0.016 (−0.049 to +0.011) | +0.020 (−0.002 to +0.049) | 88.0% |
| 2019-10-18 | +0.048 | +0.090 | −0.042 (−0.087 to +0.001) | +0.008 (−0.021 to +0.040) | 91.8% |
| 2019-10-30 | +0.035 | +0.049 | −0.014 (−0.059 to +0.024) | +0.028 (−0.001 to +0.061) | 83.2% |
| 2019-12-30 | +0.009 | +0.079 | −0.071 (−0.121 to −0.020) | +0.003 (−0.024 to +0.034) | 90.9% |
| 2020-01-30 | +0.084 | +0.092 | −0.008 (−0.056 to +0.026) | +0.026 (−0.003 to +0.057) | 94.6% |

The whole-day list is at a test of 20 seconds; the best honest list is active so far at 5 seconds on every day. The first range draws the 200 stocks again 2,000 times and chooses the best honest list again each time.

So the conclusion of docs/22 holds on every day, and more firmly than one day could show. The whole-day list never beats the best honest list: the gap is negative on all eight days, and on three of them (30 January, 30 July and 30 December 2019) the honest list is ahead with the range clear of zero. Against the honest list at its own test the whole-day list is ahead on all eight days, by +0.003 to +0.044, but the range clears zero on one day only. And 83% to 95% of the stocks it names before they are active are already on the honest list at 5 seconds. What the hindsight buys is mostly the choice of a strict test, which an honest list can undo by being looser.

## The three symbol-days, and a check that had stopped running

The single-stock check, `scripts/diff_itch.py`, runs on the symbol-days of docs/12 and docs/13: Apple on 30 December 2019, and CROX and TRNX on 30 January 2020. Their exports were not on this machine, so the check, and the 24 planted bugs that need it, had been skipped on every full run since. With the tapes found, the three days were exported again with `scripts/export_itch.py`.

The check then failed on CROX. In `pipeline.hto`, `momentum` at 19:59:36 UTC was 3624.3936570829674 compiled and 3624.3936635835403 by hand, 1.8e-9 apart, against an allowed 1e-9. The 60-second window there holds two returns, 3.9012e-4 and 3.9027e-4, so its spread, 1.08e-7, is about 3,600 times smaller than the returns. Worked out in exact fractions, `momentum` is 3624.3936570829674: the compiled program is right to the bit, and the hand-written version is the one that is off.

The cause is in the check. Since docs/41 the runtime works out each trailing `std` from the window's own rows. `scripts/pipeline_by_hand.py` still used pandas' rolling `std`, which keeps running sums and loses about that much when the spread is so much smaller than the values. The hand-written spread now takes each window's returns and computes the standard deviation in two passes with numpy, which shares nothing with the runtime. On Apple, the largest difference from the compiled program fell from 8.43e-11 to 8.88e-16.

All three days now pass every part of the check: the export against a second reading of the tape, the four pipelines by hand, the reference interpreter on every output row, and 20 cuts with the future changed. `scripts/check_demo.py` prints the same figures as before. The 24 planted bugs that had been skipped are all caught. On the full run that followed (`planted_bugs.py --jobs 8`, 74 minutes) all 701 ran and all 701 were caught, the first full run with none skipped.

## How long

One run of each, all on one Apple M-series Mac, with other checks running at the same time, so these are rough: `diff_panel.py` 19 minutes for the eight days, the C++ live check 23 minutes, Rust 23, OCaml 35, `check_beta_real_day.py` 4, `check_beta_real_day_backends.py` 3, `fair_baseline.py` 1.5 and `demo_universe.py` under 1. One compiled run of `many_stocks` in pandas over a whole day took 5.1 to 7.2 s.

## Limits

- Eight days from one exchange, all in 2019 and early 2020. None is a half day or had a market-wide halt, and the most traded stock each day is one of four large ones (AAPL, AMD, MSFT, NFLX).
- The panels are still chosen with hindsight: a stock is a candidate only if it trades that day (docs/20).
- CI has no exchange data, so none of this runs there; it runs where the tapes are.
- The planted bugs on many stocks run against 2020-01-30 only, as before.
- The symbol-days are still the three of docs/13; `diff_itch.py` runs on whatever is exported, so more can be added with `export_itch.py --tape --symbol`.
