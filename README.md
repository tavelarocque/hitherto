# Hitherto

[![CI](https://github.com/tavelarocque/hitherto/actions/workflows/ci.yml/badge.svg)](https://github.com/tavelarocque/hitherto/actions/workflows/ci.yml)

Hitherto is a small typed language for time-series feature pipelines. Its compiler rejects any feature that reads the future, then emits ordinary Python with pandas. The name means "up to this point in time", which is all a feature is allowed to see.

Look-ahead bias is the classic silent bug in a backtest. A feature at time t quietly uses data that only existed after t, the backtest looks excellent, and the live strategy fails. Hitherto puts the check in the type system, so the mistake is a compile error with a line number.

`WRITEUP.md` is the whole project on one page.

## What it looks like

A program declares its inputs, builds streams from them, and marks each output as a `feature` or a `label`.

```
input mid  : Stream[event, lag 0ms]
input flow : Stream[event, lag 0ms]

let mid_1s  = bar(mid, 1s, last)
let ret_1s  = mid_1s / shift(mid_1s, 1s) - 1

feature smooth = rolling(ret_1s, 10s, centred, mean)
```

A window centred on the present takes half its values from the future. The compiler says so, says where, and says how to fix it. This is `examples/leak_window.hto` with a few lines left out, which is why the message points at line 11:

```
leak_window.hto:11:18: error: feature reads the future
  feature `smooth` has lag +5s, and a feature needs a lag of zero or less
  cause : rolling(..., 10s, centred, ...) at 11:18 adds +5s
  hint  : use `trailing`, or shift the input back by 5s
```

No Python is produced for a rejected program. An accepted one compiles to a single function:

```python
def run(mid, flow):
    mid = hto_rt.as_stream("mid", mid, bar=None)
    flow = hto_rt.as_stream("flow", flow, bar=None)
    clock = hto_rt.bar(mid, pd.Timedelta("1s"), "count")
    mid_1s = hto_rt.asof(clock, mid)
    ret_1s = mid_1s / mid_1s.shift(freq=pd.Timedelta("1s")) - 1
    ...
    return {
        "features": {"momentum": momentum, "imbalance": imbalance},
        "labels": {"fwd_ret": fwd_ret},
    }
```

## What a leak is worth

`python3 scripts/demo.py` takes three programs the compiler refuses and measures what each refused feature would have been. The compiler lets a `label` look ahead, so the same expression declared as a label does compile, and that gives the leaky series from the same generated code. Beside it goes the feature repaired the way the hint says.

The table is from one day of Apple, 30 December 2019, from NASDAQ TotalView-ITCH. The second column is the correlation with the price move over the next five seconds. The third is at how many of twenty cut times a row that was already known changed when the data after the cut was changed.

| Feature | Correlation with the next 5 seconds | Cuts at which a known row changed |
| --- | --- | --- |
| Window centred on the present, refused | +0.566 | 15 of 20 |
| The same window, trailing | +0.042 | 0 of 20 |
| Bars stamped with their start time, refused | +0.501 | 7 of 20 |
| The same bars, stamped at their end | +0.074 | 0 of 20 |
| Z-score over the whole sample, refused | +0.058 | 20 of 20 |
| The same z-score, expanding | +0.060 | 0 of 20 |

Two of the three leaks turn a feature with almost no relation to the future into one with a correlation of a half or more. The third predicts nothing extra. It is still a leak: its every value depends on data from later in the day, so it cannot be computed live, and the compiler refuses it for that reason and not for its score.

These are correlations on one day of one stock. They say nothing about profit. On an invented random walk, where there is nothing to predict, the same script gives +0.711 and +0.441 for the first two refused features. The arithmetic of a random walk says a five-second and a one-second look ahead should give 0.707 and 0.447.

## Many stocks

A program can hold a `Panel`, which is one stream for each stock, and compare stocks with one another at each moment. Which stocks are compared is a `Universe`, and a universe has a lag of its own: a list of the stocks trading now is known now, and a list of the stocks that trade at some point today is known at the close.

```
let traded = ever(ret)
feature relative = across(ret, traded, demean)
```

```
leak_universe.hto:16:20: error: feature reads the future
  feature `relative` has lag `future`, and a feature needs a lag of zero or less
  cause : ever(...) at 14:16 uses the whole sample
  hint  : use `present`, which lists the symbols that have a value at each bar
```

`python3 scripts/demo_universe.py` measures what such a list knows, on 200 NASDAQ stocks on 30 January 2020. A stock is called active when it has traded in at least 20 different seconds of the last ten minutes. A filter run over the whole day keeps every stock that is active at some point, 111 of the 200, and lists them from the open.

| Group, once a minute | Stocks, on average | Share whose price moves in the next 5 minutes |
| --- | --- | --- |
| Active now | 29.2 | 96.3% |
| Active earlier today, not now | 39.3 | 78.5% |
| On the whole-day list, not active yet | 42.5 | 78.3% |
| Never active that day | 83.2 | 26.8% |

The third row is the leak: stocks that are on the list only because of something they have not done yet.

That is worth less than it looks. Being on the whole-day list has a correlation of +0.084 with the size of the next five-minute move, against +0.058 for the stocks active so far, and both of those use the same test of 20 seconds. `python3 scripts/fair_baseline.py` repeats the measurement with the test at 5, 10, 15 and 20 seconds, so the whole-day list is held against the best honest list and not one chosen to suit it. An honest list that asks for 5 seconds has +0.092. Of the 42.5 stocks the whole-day list names early, 40.2 are already on that looser honest list.

| Comparison | Gap in correlation | With the 200 stocks drawn again 2,000 times |
| --- | --- | --- |
| Whole-day list at 20, minus the best of eight honest lists. Fixed before the run | -0.008 | -0.056 to +0.026 |
| Whole-day list minus active so far, both at 20 | +0.026 | -0.003 to +0.057 |
| Both sides choose their own test. Added after the first numbers | +0.031 | +0.006 to +0.052 |

So the comparison that was fixed in advance shows no advantage for hindsight. Held to the same test the whole-day list is ahead by 0.02 to 0.03 at each of the four tests, which is about what loosening the test gives an honest list for free.

The table is one day. On seven more days of 200 stocks (`docs/51-eight-real-days.md`) the fixed comparison is negative every time, from -0.008 to -0.071, with the range clear of zero on three days; held to the same test, the whole-day list is ahead on all eight but clear of zero on one. It is about the size of a move and not its direction, and not a profit. The reason to refuse a whole-day list is that it cannot be computed live, and that holds whatever it scores. And the checker only sees a list that is built in the program. The 200 stocks themselves were chosen by a script from those that traded that day, which is the same kind of list, made where the checker cannot see it.

## A leak that shipped

The public collection of example strategies for the freqtrade trading bot keeps a folder, [`lookahead_bias`](https://github.com/freqtrade/freqtrade-strategies/tree/main/user_data/strategies/lookahead_bias), of four strategies that its maintainers mark as reading the future. All four make the same mistake. They put an indicator on a scale from 0 to 1 using its smallest and largest value over the whole table of prices, and trade on where it sits. One of them buys when a baseline of the price is below 0.0128 on that scale, which is to say within about one percent of the lowest it will be anywhere in the data.

The compiler did not find that leak, since the maintainers had already marked it and Hitherto does not read Python. `examples/leak_minmax.hto` writes the feature in Hitherto, and the compiler refuses it:

```
leak_minmax.hto:20:17: error: feature reads the future
  feature `level` has lag `future`, and a feature needs a lag of zero or less
  cause : minmax(..., full_sample) at 20:17 uses the whole sample
  hint  : use `expanding`
```

`python3 scripts/shipped_leak.py` measures what the pattern is worth where the truth is known: 200 invented days of a price that nothing can predict, one-minute bars, entering where the scaled baseline is below a threshold and holding 30 bars. An honest rule must average zero there.

| Threshold | Scale taken over | Entries | Return per entry | Standard error |
| --- | --- | --- | --- | --- |
| 0.05 | Rows so far | 16,722 | -0.009% | 0.017% |
| 0.05 | Whole sample, the leak | 3,545 | +0.359% | 0.018% |
| 0.0128, the published value | Rows so far | 14,321 | -0.013% | 0.018% |
| 0.0128, the published value | Whole sample, the leak | 1,266 | +0.391% | 0.023% |

A 30-minute move of that price has a standard deviation of about 0.42%, so the leaking rule collects most of one typical move per trade from a price with nothing in it. These numbers are for the pattern on an invented price. They are not a backtest of the published strategy and say nothing about its results.

The first run of this measurement failed its own check, and the reason was a second look-ahead, in the evaluation. The plan averaged each day's mean return, and by that average the honest rule made +0.15% per trade, almost seven standard errors from zero. A day's mean divides by the number of entries in the day, which is not known until the day is over, and a day that keeps falling has more of them. `docs/26-minmax-and-a-shipped-leak.md` has the plan as it was written, the failure, a two-entry example that shows the bias by hand, and the statistic that replaced it. No type in this language would have caught that one: it is not in a feature.

## A leak in a library

The leak above was already marked by the people who published it. This one was looked for. The rules for what would count were written down first, in `leakhunt/PLAN.md`: a test that changes the data after a cut and shows an earlier value move, on default arguments, in something used as a feature, and not already reported. `leakhunt/harness.py` ran that test on all 355 indicators that five Python libraries expose on their defaults: ta, pandas-ta, finta, stockstats and freqtrade's technical. Nine moved. Eight were already known or read the future by what they are, such as an Ichimoku chikou span. The ninth is `STOCHRSI` in finta 1.3, the latest release:

```
((rsi - rsi.min()) / (rsi.max() - rsi.min())).rolling(window=stoch_period).mean()
```

Its docstring describes the usual indicator, RSI against its range over a set time period. The code takes the range over the whole table, so every value depends on RSI values that come later. No report of it turned up in finta's issues, its pull requests or on the web. Written in Hitherto, `examples/leak_stochrsi.hto`, it is refused.

One public freqtrade strategy buys when it is below 0.2 and sells above 0.8. `leakhunt/stochrsi_measure.py` runs that rule on 200 invented paths of a price nothing can predict, as backtested and as the indicator stood at each bar:

| Version | Trades | Return per trade | Standard error |
| --- | --- | --- | --- |
| As of each bar | 111 | +2.13% | 1.37% |
| As backtested | 122 | +2.47% | 1.19% |

The two cannot be told apart: the rule trades about once a path and each trade is mostly noise. What the leak does change is what the backtest describes. 11 of its 122 entries, 9%, were made where the indicator as it stood then was not below 0.2, which the strategy running live would not have done. `docs/28-a-leak-in-a-library.md` has the plan as written before the run, the checks, and the limits. Nothing has been reported to finta.

## Install

```
pip install hitherto
```

That installs the compiler written in Python, the command `hitherto`, and the one small module the generated code imports. It needs Python 3.11 or later and pandas 2.3 or later, and no OCaml.

```python
import hitherto

program = hitherto.compile("""
    input mid : Stream[event, lag 0ms]
    let mid_1s = bar(mid, 1s, last)
    feature ret  = mid_1s / shift(mid_1s, 1s) - 1
    label   next = lead(mid_1s, 5s) / mid_1s - 1
""")

out = program.run(mid=prices)      # prices: a pandas Series indexed by timestamps
out["features"]["ret"]
print(program.python)              # the pandas it compiled to
```

A program that reads the future raises `hitherto.CompileError`, and its text is the message shown above: where, what, the cause and a hint. Nothing is generated for it. From a shell, `hitherto file.hto` prints pandas Python, `hitherto --backend polars file.hto` prints Polars Python, `hitherto --backend stream file.hto` emits a zero-dependency live tick-by-tick `StreamEngine` (`Program.stream()`), `hitherto --backend rust file.hto` emits standalone zero-crate Rust via the optimizing SSA DAG IR (`hitherto --ir file.hto`), `hitherto --backend ocaml file.hto` lowers the same SSA DAG onto Jane Street's `Incremental` library (`Core` + `Incremental.Make ()`), `hitherto --backend cpp file.hto` emits a zero-dependency C++20 header with a batch `run` and a tick-by-tick `StreamEngine` for both stream and live panel/universe pipelines (`runtime/hto_rt.hpp`), `hitherto --check file.hto` prints each name's type, `hitherto --runtime-dir` prints the folder of the installed package that holds `hto_rt.hpp`, `hto_rt.rs` and `hto_rt_incr.ml` (so `clang++ -std=c++20 -I "$(hitherto --runtime-dir)"` builds C++ output, and the Rust and OCaml runtimes are copied from there beside the generated file), and `hitherto --lsp` starts a zero-dependency Language Server Protocol server over stdio for live `.py` and `.hto` diagnostics. The Python compiler also supports lag-polymorphic `fn` definitions, relative `.hto` module `import`s, and `Bitemporal[GRID]` point-in-time resolution (`as_of` / `latest_revision`), alongside a standalone Lean 4 soundness proof in `proofs/HithertoSoundness.lean`.

There are two compilers here and they are held to each other. `htoc` is written in OCaml and was built first. The package `hitherto` is the same four stages in Python. On every program the two must print the same tokens, the same tree, the same types, the same error at the same place and the same Python, to the character. `docs/23-a-second-generator.md` and `docs/24-a-package.md` have how.

## Auditing any Python function

You do not have to write Hitherto to test for look-ahead. `hitherto.audit` runs a function you already have, changes the data after a moment, runs it again, and reports every column whose earlier rows moved:

```
import hitherto

report = hitherto.audit(build_features, prices)   # any function from a table to a table
print(report.text())
report.raise_if_leaky()                            # in a test suite
```

```
z reads the future
  found   : with the data after 2021-05-26 changed, its value at 2020-01-01 went from 1.8021 to -0.120626
  reach   : the rest of the table: 512 of 512 earlier rows changed
```

It never reads the source, so it sees into libraries. It also removes later rows and later stocks, which finds survivorship leaks that no change of a value can show. From a shell: `hitherto --audit features.py:build_features prices.csv --time date --symbol ticker --label fwd_ret`. It is a test and not a proof, and it lists the columns it could not test: see `docs/58-auditing-any-function.md`.

## Linting Python, pandas, and Polars

The Python package also includes a static look-ahead linter for existing Python, pandas, and Polars code, built on the standard-library `ast` and `tokenize` modules with no extra dependencies. It applies the same row-availability lag model to pandas and Polars idioms (`shift(-k)` / `shift(n=-k)`, `diff(-k)`, `pct_change(-k)`, `rolling(..., center=True)`, whole-series reductions such as `.min()`, `.max()`, `.mean()`, `.std()`, and `np.mean()`, `.bfill()`, `.backward_fill()`, `.interpolate()`, `fill_null(strategy="backward")`, `resample(..., label="left")`, `merge_asof(..., direction="forward" | "nearest")`, `join_asof(..., strategy="forward" | "nearest")`, and `.fit_transform(...)`), while exempting causal windows (`rolling`, `expanding`, `ewm`, Polars `rolling_*` / `ewm_*`), scalar summary metrics, and cross-sectional `axis=1` operations. It tracks lags across local variables, pandas DataFrame columns, Polars `with_columns(...)` / `pl.col(...)` expressions, and same-file helper functions and methods, and accepts one or more files or directories:

```
hitherto --lint path/to/strategy.py
hitherto --lint path/to/research.ipynb
hitherto --lint path/to/repo/
hitherto --lint --ignore-labels path/to/repo/
hitherto --lint --format sarif path/to/repo/ > hitherto.sarif
```

It also lints Jupyter notebooks (`.ipynb`) across cells (sanitizing magic/shell lines and reporting `path#cell[N]:line:col`), traces local same-repo imported helper modules (`from .helpers import ...`, `import helpers`), and flags scikit-learn time-series split leaks (`train_test_split(...)` without `shuffle=False`, `KFold` / `ShuffleSplit`, and `fit(X)` called before `train_test_split(X, ...)`). Add `# hitherto: ignore` on a line to suppress an intentional look-ahead (such as a back-adjusted roll or training target), or pass `--ignore-labels` (`ignore_labels=True` in Python) to skip assignments to label-named targets (`fwd_ret`, `target`, `label`, `y`, `future_*`) while still flagging any feature that reads them downstream. Pass `--format json` or `--format sarif` for machine-readable output or GitHub Code Scanning annotations, or wire `.pre-commit-hooks.yaml` (`id: hitherto-lint`) into pre-commit. From Python, `hitherto.lint(source)`, `hitherto.lint_file(path)`, `hitherto.lint_notebook(path)`, `hitherto.lint_path(path)`, `hitherto.format_json(...)`, and `hitherto.format_sarif(...)` expose the same analyzer and formatters. `scripts/check_lint.py` checks 36 leaky cases (including finta's `STOCHRSI`, freqtrade's whole-table minmax, Polars pipelines, and ML split leaks), 23 honest cases, cross-file and notebook tracing, 16 dynamic changed-future pipelines, the CLI on files, notebooks, directories, JSON/SARIF, and multi-path invocations, and 34 planted bugs. Third-party installed libraries and dynamic imports are not traced across modules.

## Cross-validation that cannot leak

A label is allowed to read the future, so the training rows beside a test fold read the same future prices the fold is scored on. `hitherto.PurgedSplit(program)` makes folds by time with those rows taken out, and works out how many from the program: how far its label reads ahead and how far its features read back. It plugs into scikit-learn as a `cv=`, and `check(X, train, test)` refuses any split, made anywhere, whose training rows read what the test labels read. `scripts/check_purged_cv.py` changes every input row in each test fold's stretch and requires every kept training row to come out the same.

On the 200 stocks of 30 January 2020, a gradient-boosted model of `many_stocks.hto`'s features scores an out-of-sample IC of +0.051 under shuffled k-fold and +0.033 under `PurgedSplit` walk-forward, with R² +0.0016 against −0.0119. The walkthrough is [docs/40](docs/40-purged-cv.md).

## Robots: latency is a lag

A robot dataset stamps each frame with when it happened; a policy on the robot gets it later. Declared as an input's lag (`input cam_x : Stream[event, lag 40ms]`), that delay is held to the same rule as market data, so a feature that reads the camera at its exposure time is refused, and so is putting the joints on the camera's clock with the next reading after each image. `hitherto.robot.check_delta_timestamps` checks the frame offsets a LeRobot loader asks for against each input's latency and gives the offsets that are safe, and `audit_lerobot` reports a dataset's timing. On 51 simulated teleoperation datasets every timestamp turned out to be `frame_index / fps`: the delay has to be measured elsewhere and declared. The walkthrough is [docs/54](docs/54-robots-latency-is-a-lag.md).

## Try it

```
python3 scripts/demo.py
```

The demo needs Python 3 with pandas. It compiles with `htoc` if that has been built with `dune build`, and with the compiler in Python if not, and prints the same either way. With no market data present it runs on an invented hour, so it works on a fresh clone.

## The idea

Every stream carries an availability lag in its type: how long after a row's timestamp its value is really known. Each operation has a rule for what it does to the lag. Anything declared a `feature` must end with a lag of zero or less. A `label` may look ahead, because it is a prediction target and not an input. Lags exist only at compile time. The emitted Python carries plain pandas objects.

| Operation | Resulting lag |
| --- | --- |
| Arithmetic on two streams (same grid) | The larger of the two lags |
| A stream combined with a number | Unchanged |
| `shift(s, d)` | Lag minus d |
| `lead(s, d)` | Lag plus d |
| `rolling(s, w, trailing, f)` | Unchanged |
| `rolling(s, w, centred, f)` | Lag plus half of w; on a bar grid, plus the whole bars that fit in half of w |
| `rolling(s, w, MODE, f, n)` | The same as without the minimum count n |
| `paired(a, b, w, trailing, h)` (same grid) | The larger of the two lags |
| `paired(a, b, w, centred, h)` | The larger of the two lags plus half of w, as for `rolling` |
| `bar(s, d, f)` | Unchanged, on the grid `bar d` |
| `bar(s, d, f, at_start)` | Lag plus d, on the grid `bar d` |
| `asof(a, b)` | The larger of the two lags, on the grid of a |
| `asof(a, b, forward)` | `future`, which no shift can repair |
| `zscore(s, expanding)` | Unchanged |
| `zscore(s, full_sample)` | `future` |
| `minmax(s, expanding)` | Unchanged |
| `minmax(s, full_sample)` | `future` |
| `ewm(s, halflife, mean \| std)` | Unchanged |
| `fill(s, x)`, x a number | Unchanged |
| `fill(s, b)`, b a stream (same grid) | The larger of the two lags |
| Any of the above on a `Panel` | The same rule, for each symbol |
| A stream combined with a panel (same grid) | The larger of the two lags, and the result is a panel |
| `shift(u, d)`, `lead(u, d)` on a `Universe` | Lag minus d, lag plus d |
| `across(p, u, MODE)` (same bar grid) | The larger of the panel's lag and the universe's lag |
| `present(p)`, `top(p, n)` | A universe with the lag of p |
| `ever(p)` | A universe with lag `future` |
| `feature x = e` | Must be zero or less |
| `label y = e` | Any lag |

On a bar grid, the amount in a `shift` or `lead` and the window in a `rolling` must be a whole number of bars.

The typing idea follows Xavier Fonseca's "Look-Ahead-Freedom as Temporal Non-Interference" (arXiv 2607.04958). Three rules here are that paper's: combining takes the maximum, a trailing window keeps the lag, and a feature is checked the way the paper checks a decision. The rules for `shift`, `lead`, centred windows, bar labelling, full-sample statistics, `fill`, a minimum count, unary/ternary pointwise ops and bitemporal `as_of` are additions made here. `docs/06-lag-rules.md`, `docs/07-asof-and-grids.md`, `docs/08-zscore-and-causes.md`, `docs/14-fill.md`, `docs/16-enough-data.md` and `docs/17-many-stocks.md` give a written argument for each rule, and the core calculus (including `shift`/`lead`, windows, bar labelling, `asof`, `zscore`/`minmax`, unary/ternary pointwise ops, and bitemporal `as_of`) is machine-checked in Lean 4.36.0 (`proofs/HithertoSoundness.lean`, zero `sorry`, zero external dependencies). The generated runtimes are verified by differential and changed-future tests rather than formal extraction.

## The language on one page

A program is a list of declarations, one per line. `#` starts a comment.

```
input NAME : TYPE            a value supplied when the program runs
let NAME = EXPR              a name for an expression
let NAME : TYPE = EXPR       the same, with a type the checker verifies
feature NAME = EXPR          an output that must not read the future
label NAME = EXPR            an output that may
```

The types are `Num`, `Duration`, `Stream[GRID, lag D]`, `Panel[GRID, lag D]` and `Universe[GRID, lag D]`. A grid is `event`, for rows at any time, or `bar D`, for rows at whole multiples of D. A duration is a whole number and a unit with nothing between them: `ns`, `us`, `ms`, `s` or `min`. A lag may be negative.

A panel is one stream for each symbol. Every function below takes a panel wherever it takes a stream and works on each symbol by itself. A universe says which symbols count at each bar, with a lag of its own. It is not a series: it can be declared, built from a panel, moved in time and handed to `across`, and nothing else.

In generated code a panel is a dict from symbol to pandas Series, and a universe a dict from symbol to the DatetimeIndex of the bars at which it is a member. Four things hold for panels that a single stream never needed. A symbol with no rows and a symbol that is not there are the same thing. Two panels are matched over every symbol either has. A stream that gives rows beside a panel, as in arithmetic, is cut for each symbol to start at that symbol's first row, and a stream a panel only reads, as in `asof(panel, stream)`, is read whole. And the bars of a panel run from each symbol's first row to a moment worked out from the end of the whole sample, not to where that symbol's rows or that panel's rows stop. The bars of a plain stream do the same (docs/53). Each of these is there because the more obvious definition let the future show through which rows exist. `docs/19-panels-that-run.md` has the cases, and `docs/20-real-stocks.md` the one real data corrected.

Expressions are numbers, names, `+ - * /`, a leading minus, brackets, and calls to thirteen functions.

| Function | Meaning |
| --- | --- |
| `shift(s, d)` | Every row of s moved later by d |
| `lead(s, d)` | Every row of s moved earlier by d |
| `rolling(s, w, MODE, AGG)` | At each row, AGG over a window of width w. MODE is `trailing` or `centred`. A fifth argument, a whole number n, makes the result missing unless the window holds at least n values |
| `paired(a, b, w, MODE, HOW)` | At each row of a or b, the covariance (`cov`), correlation (`corr`) or beta of a against b (`beta`) over the pairs in a window of width w: the rows where both have a value. MODE and a sixth argument n are as for `rolling`, with n counting pairs. Two event streams rarely share a timestamp, so put one on the other's clock with `asof` first |
| `bar(s, d, AGG)` | One row per bar of width d, stamped at its end, from the bar of the first row to the bar that holds a moment worked out from the end of the sample, not to the last row of s. A fourth argument `at_start` stamps the start |
| `asof(a, b)` | At each row of a, the latest value of b at or before it. A third argument `forward` reads the next one |
| `zscore(s, MODE)` | Each value less the mean, over the spread. MODE is `expanding` or `full_sample` |
| `minmax(s, MODE)` | Each value on a scale from 0 at the smallest to 1 at the largest. MODE is `expanding` or `full_sample`. Missing where the smallest and largest are the same |
| `fill(s, x)` | s with x wherever its value is missing. x is a number, or a second stream on the same grid, read at the same timestamp |
| `across(p, u, MODE)` | At each bar, the values of panel p compared over the members of universe u that have a value there. `demean` is the value less the group's mean, `zscore` that over the group's spread, and `rank` runs from 0 for the smallest to 1 for the largest: each gives a panel with the rows of p, missing for a symbol outside the group. `mean`, `sum` and `count` give one number for the group, so a stream |
| `present(p)` | The universe of symbols for which p has a value at each bar |
| `top(p, n)` | The universe of the n symbols with the largest values of p at each bar. Equal values go to the symbol whose name sorts first |
| `ever(p)` | The universe of symbols for which p has a value at any time in the sample. No feature can use it |

AGG is one of `sum`, `mean`, `std`, `min`, `max`, `first`, `last`, `count`. An aggregation ignores missing values. With none present it is missing, except `count`, which is zero. With a minimum count, every aggregation is missing below it, `count` included.

A duration is not a number. `5s * 2` is an error, and a negative shift is written `lead`.

## How it was checked

The compiler was built in twenty steps, and each step had to pass the same four kinds of check before the next began.

**Expect tests.** 201 of them, recording the exact output for small programs, including every error message.

**Independent references.** The lexer, the parser and the type checker each have a second implementation in Python, written separately. The two are compared on thousands of random programs, valid and invalid, down to the position and text of every error. The code generator has a second implementation in Python too. That one is a port and not an independent design, and it has to write the same Python as the OCaml one, character for character, on every program.

**The promise itself.** The generated Python is compared with a reference interpreter that uses no pandas. Then every program is run twice, on two data sets that agree on everything available by a cut time and differ after it, and every output row the type checker says was known by then must be identical. To show that test can fail, outputs that are late by design are also treated as features, and their leak must show. For programs with many stocks, the second data set also changes which stocks there are after the cut: a stock may stop, carry on, come back or appear for the first time, and a whole panel may stop.

**Planted bugs.** 736 deliberate bugs, each applied to a copy of the repository: in both compilers, the runtimes, the package, the real-data scripts, the demo and the two measurements. Every one must be caught by at least one check, one of them only on pandas 3.1 or later, where it changes anything. On the last full run (`planted_bugs.py --jobs 8`, with the single-stock days, the 200-stock days and the raw ITCH files at hand) all 711 ran and all 711 were caught.

It has also been run on real data: three symbol-days from NASDAQ TotalView-ITCH, from Apple down to the median stock by trading activity. On each, the compiled output was compared with a hand-written pandas version and with the reference interpreter on every row. Real data found things invented data had not, and `docs/12-one-real-day.md` and `docs/13-thin-stocks.md` describe them.

The programs with many stocks have been run on eight real days of 200 NASDAQ stocks each, from 30 January 2019 to 30 January 2020, chosen by one fixed rule from the least traded stock of the day to the most (`docs/51-eight-real-days.md`). On every day `many_stocks` agrees with a hand-written version on every row (248,987,682 in all), no row known by a cut changes when the day after it is changed (1,187,939,982 rows over 80 cuts), the two beta programs agree with pandas in pandas, Polars and OCaml, and the live C++, Rust and OCaml engines match pandas on all 213,127,174 feature rows, in time order and with rows up to 2 s late. The measurement of what a list made with hindsight knows (`scripts/fair_baseline.py`) gives the answer of 30 January 2020 on all eight: the whole-day list never beats the best honest list, and on three days the honest list is ahead with the resampled range clear of zero.

The program for many stocks has been run on eight real days of 200 NASDAQ stocks, chosen each day by a fixed rule to run from the least traded to the most. A hand-written version on one table agrees on all 31,363,813 output rows of 30 January 2020 (248,987,682 over the eight days), the reference interpreter agrees on short stretches, and with the day changed after each of ten cut times, stocks stopping and vanishing among the changes, every row known by the cut stayed identical. `docs/20-real-stocks.md` has it, with a measurement of what a list of stocks made with hindsight knows.

Compiled to standalone zero-crate Rust (`--backend rust`, `rustc -O`, single-threaded) and run on the same 200-stock NASDAQ TotalView-ITCH day (`scripts/bench_rust_panel.py`), `examples/many_stocks.hto` produces all 31,363,813 rows in 1.89 s best / 1.94 s median (16.62M rows/s) versus 3.64 s in pandas 3.1.1 and 7.76 s in Polars, with 0 NaN differences, bit-for-bit `0.00e+00` agreement on 6 of 7 outputs (`imbalance`, `excess`, `relative`, `vs_market`, `strength`, `fwd_ret`), and `6.76e-12` max relative difference on `momentum`.

Since trailing sums, means and spreads were worked out from each window's own rows in Rust and C++ as in pandas (docs/43), all 7 outputs match pandas to the bit on all 31,363,813 rows, `momentum` included (`scripts/bench_rust_panel.py --verify`, on an Apple M5 Pro). `paired` compiles to every backend: on `examples/market_beta.hto` on the same 200-stock day, Rust and C++ match pandas to the bit on all 301,412 output rows (`scripts/bench_market_beta_real_day.py`), Polars matches within 3.21e-11 relative and OCaml Incremental within 2.08e-11 on all 226,059 feature rows, with 0 missing-value differences in either (`scripts/check_beta_real_day_backends.py`).

Compiled to OCaml against Jane Street's `Incremental` (`--backend ocaml`, `dune build --profile release`, `core v0.17.2`, `incremental v0.17.0`) and replayed tick-by-tick over real `2020-01-30` NASDAQ TotalView-ITCH `MSFT` (`107,931` ticks, `scripts/bench_ocaml_incr.py`), `examples/pipeline_fill.hto` runs in 0.0863 s best / 0.1250 s median (1,250,576 ticks/s, 9.7x faster than the Python streaming engine at 0.8397 s / 128,541 ticks/s), with 0 NaN differences against pandas, bit-for-bit `0.00e+00` on `imbalance` (23,400 rows), and `4.73e-14` max abs / `1.05e-13` max rel diff on `momentum` (23,401 rows).

The OCaml backend also compiles programs over many stocks (`scripts/check_ocaml_panels.py`): on invented data for six stocks that start and stop at different times, `examples/many_stocks.hto` matches pandas on all 9,944 feature rows within 1e-9 relative, and `paired` programs (`examples/market_beta.hto`, `examples/market_beta_lagged.hto`, stream and panel pairs) match pandas on all 12,161 feature rows within 1e-9 relative. Both the OCaml Incremental backend (`scripts/check_ocaml_live.py`, `docs/45-live-panels-in-ocaml.md`) and the Python streaming backend (`scripts/check_stream_live.py`, `docs/39-live-across.md`) run `top` and `across` live with watermarks: replayed one row at a time across four invented panels, 98.9% to 99.3% of the rows of `relative`, `strength` and `vs_market` come out before the end, a median 0.20 s after their bar closes, matching pandas within 1e-9 relative and releasing every row on the exact same push in both backends.

Compiled to C++20 (`--backend cpp`, `g++ -O3`) and linked with `itchbook`'s `FastBook` order book (`scripts/bench_cpp_itchbook.py`), `examples/pipeline_fill.hto` runs as a `StreamEngine` fed from the book's executions: on an invented one-symbol workload of 1,000,010 book messages, book and features together took 27.1 ns per message and the engine alone 22.8 ns per event, on one Linux machine. Against pandas on the same 500,000 events, `imbalance` is identical to the bit on 1,502 rows and `momentum` is within 1.41e-15 relative on 1,503 rows, with no missing-value differences. That workload is invented; `docs/37-cpp-backend-and-itchbook-bridge.md` says what it is. `scripts/check_itch_day_live.py` runs real days the same way: it reads each of the eight raw NASDAQ ITCH files (2,671,544,615 messages) through itchbook's parser and book, applies the export rules as records arrive, and runs a C++20 engine for every symbol that trades, about 7,500 a day. Every exported symbol's inputs are identical to the bit to the exports (1,609 symbol-days), and its 68,939,424 feature rows to pandas. A day takes 51 to 83 s on an Apple M5 Pro, of which the features take about 20 s. An invented ITCH day, written by the script, meets the rules no real day brings to an exported symbol (a locked or crossed quote, a halt, a flagged execution), and the two routes agree on it too (`docs/52-a-raw-itch-day-live.md`).

The C++20 backend also emits a live watermark-driven `StreamEngine` for panel and universe programs (`scripts/check_cpp_live.py`, `docs/46-live-panels-in-cpp.md`). Across the four invented panels, 98.9% to 99.3% of `relative`, `strength` and `vs_market` rows are released before flush (median lag 0.20 s), matching pandas within 1e-9 relative and releasing every row on the exact same push as `runtime/hto_rt_stream.py`. On the real 200-stock day (529,667 input rows, Apple Clang 21.0.0 `-O2`), all 26,856,582 feature rows match pandas within 1e-9 relative, 100.0% of cross-sectional rows are released before flush, the first 20,000 real inputs match Python streaming push-for-push across 221,446 feature rows, and compute-only replay takes 1.39 s best of three (2,617.8 ns/event with interned symbol IDs; 2,672.3 ns/event with `string_view` lookups).

The Rust backend emits the same live `StreamEngine`, ported operator by operator from the C++ one, for causal programs of streams, panels and universes (`scripts/check_rust_live.py`, `docs/49-live-panels-in-rust.md`). It replays the same four programs with the same checks: every row matches pandas within 1e-9 relative and comes out on the same push as `runtime/hto_rt_stream.py`. On the real 200-stock day all 26,856,582 feature rows match pandas, every cross-sectional row comes out before the end of the day, and compute-only replay takes 1.13 s best of three (2,134.9 ns/event with interned symbol IDs, rustc 1.100.1 `-O` on an Apple M-series Mac, where the C++20 engine took 2,680.6 ns/event in the same run).

All four live engines take a lateness (`set_lateness`, `scripts/check_late_rows.py`, `docs/50-late-rows.md`). A row may come up to that much earlier than the latest row seen; it is held and goes in, in time order, once the latest row is that far past it, and a row later than that is refused. The operators still see rows in time order, so every feature row has the same bits as in an in-order replay, only later. With each row delayed by up to 2 s, the real 200-stock day still gives 26,856,582 feature rows that match pandas in C++, Rust and OCaml, and the push each row comes out on matches the Python engine and a model of the buffer written apart from it.

All of this was measured on one Linux machine with OCaml 4.14.1 and pandas 3.0.5. The tests of the generated code, on invented and real data, were repeated on pandas 2.3.3 and 3.1.1.

The sum, the mean and the standard deviation of a bar are added up by the runtime and not by pandas. In pandas 3.1 a grouped sum depends, in its last digit, on whether the series has a missing value anywhere, including later, and with the sums left to pandas the test above failed there. `docs/27-sums-of-its-own.md` has the account. The runtime's method is the one pandas used up to 3.0, so on those versions every digit is what it was.

## Limits

The compiler checks declared lags, not reality. An input declared with the wrong lag still compiles.

It sees one kind of leak in features. `PurgedSplit` adds a second, in splits: training rows that read what a test fold is scored on. Survivorship bias, restated data, a model tuned by hand on its test folds and a language model that memorised the answer all pass.

The core lag calculus and bitemporal `as_of` rules are machine-checked in Lean 4 (`proofs/HithertoSoundness.lean`, zero `sorry`), while the generated pandas, Polars, streaming, Rust and C++ runtimes are verified by differential and changed-future testing rather than formal extraction: "tested" is the right word for the generated runtimes, not "proven". The loops of the Rust runtime for most operators are also modelled in Lean, and the proof covers programs built from those models with nothing assumed about an operator or about which stocks come later (`docs/57-proving-the-operators.md`). The Rust is run against the models on random cases, which is testing again.

The changed-future test holds one thing fixed: the moment the sample as a whole ends, which live is simply now. A leak that worked only through that moment would not be seen. Where a stream's rows stop, where a stock's rows stop, and where a panel's rows stop are not held fixed. Until docs/53 each stream's own end was held fixed too, and that hid a leak: a stream's bars ran to its own last row, so `asof(c, bar(s, 1s, count))` said 0 or 1 before the cut according to whether s traded again later.

A feature free of look-ahead is not a good feature. On a thinly traded stock the example pipeline is mostly zeros, or with a minimum count mostly missing. A minimum count is a number of values and says nothing about how they are spread in time, and bars and z-scores have none.

Programs with many stocks have run on eight real days of 200 stocks (docs/51), each checked against a hand-written table. All 2,301 NASDAQ common stocks that traded on 30 January 2020 ran in 50.35 seconds with 6.69 GB peak memory on an 8 GB machine (358,787,861 rows; one changed-future cut checked). That run is one day, all eight days are one exchange, and the stocks included are chosen by what traded that day, outside the checker. The argument that the rows of a panel do not leak is on paper, and the first drafts of those definitions were wrong six times before the tests and the real day agreed.

A universe built from the whole sample is refused in a feature. That is the only kind of survivorship caught. Which symbols a panel holds comes from the data and is outside the checker: a file of survivors gives a panel of survivors, and a universe input with a false declared lag is believed.

Adding a bar up in the runtime costs time. On two million rows that step takes 0.2 to 0.4 seconds where pandas alone takes 0.03, and the day of 200 stocks runs in 8.3 seconds where it ran in 6.9. Trailing rolling sums, means and spreads are worked out from each window's own rows (docs/41), so their last bits do not depend on data before the window; that costs about 45% on the 200-stock day. Centred windows are still pandas' own, `paired` ones included. The OCaml Incremental backend only compiles causal trailing windows (for both `rolling` and `paired`) and refuses centred ones in features. Live mode in the Python streaming, OCaml Incremental, C++20 and Rust backends requires rows to arrive in time order across all inputs, or with `set_lateness`, no later than a set lateness; it refuses a row later than that rather than correcting rows already released, and held rows wait for later rows, not for a clock.

How far a series reaches is worked out in 64-bit arithmetic that wraps round, in both generators. Two shifts of 292 years each would give a wrong moment. No run can reach it, since pandas refuses the first of those shifts with an overflow error.

Three single-stock days and eight days of 200 stocks is all the real data it has seen, all from one exchange, and that data is a tape of executions, so the mid-quote is known only at the moments something traded.

## Build and test

```
dune build
dune test
```

Requirements: OCaml, dune 3.0 or later, Menhir and ppx_expect. The generated Python and its tests need Python 3 with pandas. The real-data scripts also need pyarrow.

A program can also be compiled with Python alone: `python3 -m hitherto examples/pipeline.hto` prints what `htoc examples/pipeline.hto` prints, and the same goes for `--tokens`, `--parse`, `--ast` and `--check`.

After `dune build`:

```
python3 scripts/demo.py             # the demo above
python3 scripts/check_demo.py       # the demo's numbers, by a second route
python3 scripts/diff_lexer.py       # the lexer against its reference
python3 scripts/diff_parser.py      # the parser against its reference
python3 scripts/diff_check.py       # the type checker against its reference
python3 scripts/diff_emit.py        # the generated Python: its values, and that it cannot see the future
python3 scripts/diff_gen.py         # the code generator against its second implementation in Python
python3 scripts/check_package.py    # the Python command line and functions, and a pip install with no OCaml
python3 scripts/check_without_ocaml.py   # what works with no htoc at all; the only check that needs none
python3 scripts/check_ocaml_live.py # live watermarks, top and across in OCaml Incremental (needs core + incremental)
python3 scripts/check_cpp_live.py   # live watermarks, top and across in C++20 (needs clang++ or g++)
python3 scripts/check_rust_live.py  # live watermarks, top and across in Rust (needs rustc)
python3 scripts/check_late_rows.py  # late rows in live mode, against a model of the buffer
python3 scripts/check_native_operators.py  # every operator in Rust and C++20, where/clip mixes everywhere (needs rustc)
python3 scripts/check_random_leaks.py  # random programs over every operator and input kind: none may see the future sooner than its lag says
python3 scripts/check_audit.py  # hitherto.audit on leaks written by hand and on random programs whose lags the checker knows
python3 scripts/check_random_live.py  # random features in the live engine, fed row by row, against pandas
python3 scripts/check_random_native.py  # random programs in compiled Rust and C++20, every output against pandas
python3 scripts/check_input_order.py  # inputs out of order or off their grid are refused by pandas, Rust and C++20
python3 scripts/check_lean_model.py  # the Lean models of the stream operators against the Rust runtime on random cases (needs lean and rustc)
python3 scripts/check_names.py      # keywords and generated names as inputs, numbers and features, in every backend
python3 scripts/check_lean_lags.py  # the checker's lags against the rules in the Lean proof, on random programs (needs lean)
python3 scripts/planted_bugs.py --first   # deliberate bugs the tests must catch; about half an hour
python3 scripts/demo_synthetic.py   # the original target program on invented data
```

These need real days in `demo/data/`, which git ignores because exchange data does not belong in a repository. The days are exported from a tape, which is the file of executions that `itch-trades` in [itchbook](https://github.com/tavelarocque/itchbook) writes from a NASDAQ TotalView-ITCH file. Set `HITHERTO_ITCH_TAPES` to the folder that holds the tapes.

```
python3 scripts/export_itch.py      # write demo/data/ from an itchbook tape (needs the tape)
python3 scripts/diff_itch.py        # the compiled pipelines on every exported day, checked four ways
python3 scripts/demo_itch.py        # compile a pipeline and run it on a real day
python3 scripts/export_panel.py     # write demo/data/panels/: 200 stocks of one day (needs the tape; --tape for another day)
python3 scripts/diff_panel.py       # the many-stocks program on every exported day, checked five ways
python3 scripts/check_beta_real_day.py          # the two beta programs on those 200, by hand and with the day changed (dates or `all`)
python3 scripts/measure_lagged_beta.py          # why their betas are low at high frequency (docs/44)
python3 scripts/bench_market_beta_real_day.py   # the same in Rust and C++, to the bit against pandas
python3 scripts/check_beta_real_day_backends.py # the two beta programs in Polars and OCaml, against pandas (dates or `all`)
python3 scripts/check_cpp_live.py --only-real-day --day all  # the live engine on every exported day; likewise check_rust_live.py, check_ocaml_live.py
python3 scripts/check_itch_day_live.py          # the raw ITCH file of each exported day through itchbook into a C++20 engine per symbol (docs/52)
python3 scripts/demo_universe.py    # what a list of stocks made with hindsight knows
python3 scripts/fair_baseline.py    # the same against looser honest lists, with a second route
python3 scripts/shipped_leak.py     # the leak of four published strategies, on invented days (no tape needed)
```

## Command line

```
htoc --tokens file.hto    print the tokens with their source spans
htoc --parse file.hto     parse and print the program back in canonical form
htoc --ast file.hto       the same, as a tree with the source span of every node
htoc --check file.hto     type check and print the type of every declaration
htoc file.hto             compile to Python and print it
htoc file.hto -o out.py   compile to Python and write it to a file
```

The generated file defines one function, `run`, which takes a pandas Series indexed by timestamp for each stream input and returns `{"features": {...}, "labels": {...}}`. It imports `hto_rt` from the `runtime` folder, so keep that file beside it or on the Python path.

## Examples

`examples/pipeline.hto` is the first target program: mid-prices and signed trade sizes go in, two features and one training label come out.

`examples/pipeline_carry.hto` is the same program with one change that real data called for. A quiet second keeps the last known price, written with a clock of bar counts and an `asof` against it.

`examples/pipeline_fill.hto` goes one step further, for stocks that trade a few hundred times a day. A second with no trade has zero flow, and a minute with no price change has zero momentum, each written with `fill`. It is the version the demo runs.

`examples/pipeline_enough.hto` is the first program again, repaired a different way. Its spread needs ten returns, taken over a minute and, where a minute has too few, over ten minutes. On the thin stock where the first program gave infinite values, it gives none.

`examples/many_stocks.hto` is the filled program with panels for inputs and one index stream beside them, followed by two universes built from the data and three features that compare stocks with `across`. It has been run on 200 real stocks.

`examples/market_beta.hto` gives each stock's beta and correlation to the index over the last hour, from one-minute returns of carried prices, and the part of its return the market does not explain. It has been run on the same 200 stocks (docs/42).

`examples/market_beta_lagged.hto` adds the beta on the index's previous minute, a Dimson beta, because many of those stocks follow the index a minute or more late. On that day it raises the median beta of the 40 most traded from 0.763 to 1.003, close to the 1.072 of five-minute returns. docs/44 has why a Hayashi-Yoshida covariance did not help there.

`examples/whole_day_universe.hto` makes three lists of active stocks from the same trades: active now, active so far today, and active at some point in the whole day. The third is refused in a feature. `scripts/demo_universe.py` measures what it knows that the other two do not, and `scripts/fair_baseline.py` repeats that with the honest lists given looser tests.

Each `leak_*.hto` file is a small program with one look-ahead leak in it. The first three are the first program with a leak added. The matching `.expected` file holds the exact error the compiler prints for it when run from the `examples` folder, and the tests compare the two byte for byte.

| File | Leak |
| --- | --- |
| `leak_window.hto` | A rolling window centred on t, which takes half its values from the future |
| `leak_bar.hto` | A bar's closing value stamped with the bar's opening time |
| `leak_zscore.hto` | A z-score computed with the mean and spread of the whole sample |
| `leak_universe.hto` | Stocks compared over the list of those that trade at some point in the sample |
| `leak_minmax.hto` | A baseline of the price scaled by its smallest and largest value over the whole sample, as in four published strategies |
| `leak_stochrsi.hto` | finta's stochastic RSI, scaled by the smallest and largest RSI of the whole table |

## Layout

```
bin/htoc.ml           command-line entry point
lib/loc.ml            source locations
lib/token.ml          the token type
lib/lexer.mll         the lexer (ocamllex)
lib/ast.ml            the syntax tree
lib/parser.mly        the grammar (Menhir)
lib/parse.ml          lexer and parser together, with one shape of error
lib/duration.ml       canonical spelling of durations
lib/print.ml          syntax tree back to source text
lib/types.ml          the checker's types and the arithmetic on lags
lib/check.ml          the type checker
lib/emit.ml           the code generator
runtime/hto_rt.py     the small Python module the generated code imports
test/                 expect tests
examples/             four versions of the pipeline, two for many stocks and six leak programs
leakhunt/             the search for a leak in five indicator libraries, and the measurement of the one found
docs/                 one prose walkthrough per build step
hitherto/             the compiler a second time, in Python: lexer.py, parser.py,
                      checker.py and emit.py, with api.py and a command line around them
pyproject.toml        what pip installs: that package and runtime/hto_rt.py
scripts/diff_gen.py   the two generators against each other, character for character
scripts/check_package.py  the Python command line, its functions, and a pip install with no OCaml
scripts/check_without_ocaml.py  the leak programs, the examples and the demo, with no htoc
.github/workflows/ci.yml  both compilers on four versions of pandas on every push, and a pip install with no OCaml on five
scripts/eval_ref.py   reference interpreter, with no pandas in it
scripts/diff_lexer.py, diff_parser.py, diff_check.py
                      the two compilers against each other on random programs
scripts/diff_emit.py  the generated Python against the reference interpreter,
                      and the test that it cannot see the future
scripts/planted_bugs.py  deliberate bugs, each on a temporary copy of the repo
scripts/demo.py       the demo: three refused programs, what each leak is worth,
                      and the accepted pipeline
scripts/check_demo.py the demo's numbers by a second route
scripts/demo_synthetic.py  the first target program on invented data
scripts/export_itch.py  one symbol's day from an itchbook tape, as the two inputs
scripts/itch_inputs.py  loading an exported day and compiling a program
scripts/pipeline_by_hand.py  the pipelines written by hand in pandas
scripts/diff_itch.py  the compiled pipelines on every exported day, checked four ways
scripts/demo_itch.py  a pipeline, compiled and run on a real day
scripts/export_panel.py  many stocks of one day from a tape, chosen by a fixed rule
scripts/many_by_hand.py  the many-stocks program written by hand on one table
scripts/diff_panel.py  the many-stocks program on real stocks, checked five ways
scripts/check_beta_real_day.py  the two beta programs on real stocks, by hand and with the day changed
scripts/measure_lagged_beta.py  the measurements behind docs/44, outside the language
scripts/bench_market_beta_real_day.py  market_beta.hto in Rust and C++ on real stocks, to the bit
scripts/check_beta_real_day_backends.py  the two beta programs in Polars and OCaml on real stocks
scripts/check_ocaml_live.py  live watermarks, top and across in OCaml Incremental, push-for-push against Python stream
scripts/check_cpp_live.py  live watermarks, top and across in C++20, push-for-push against Python stream
scripts/check_rust_live.py  live watermarks, top and across in Rust, push-for-push against Python stream
scripts/check_late_rows.py  late rows held up to a lateness in live mode, against pandas, the in-order run and a model of the buffer
scripts/check_itch_day_live.py  a raw ITCH day through itchbook's book into a C++20 live engine for every symbol, against the exports and pandas
scripts/check_native_operators.py  every operator in Rust and C++20 against pandas, and where/clip with every
                      mix of numbers, streams and panels in Rust, C++20, Polars and the Python streaming backend
scripts/check_random_leaks.py  random programs over every operator and input kind, on data that differ after a cut
scripts/check_audit.py  hitherto.audit on known leaks, honest features and random programs, against the checker's lags
scripts/check_random_live.py  random features fed to the live engine row by row, against pandas
scripts/check_random_native.py  random programs in compiled Rust and C++20, against pandas
scripts/check_input_order.py  inputs out of order, off their grid or of unequal lengths, refused by pandas, Rust and C++20
scripts/check_lean_lags.py  the lags the checker gives random programs and the ones the Lean proof speaks of
scripts/check_lean_model.py  the Lean models of the stream operators and runtime/hto_rt.rs on the same random cases
scripts/check_antt.py  the mathematics of the Rattle draft of asof, with AnTT (needs a build of it; not in CI)
scripts/check_names.py  every keyword and generated name, as an input, a number and a feature, in every backend
scripts/demo_universe.py  what a list of stocks made with hindsight knows
scripts/fair_baseline.py  the same at looser tests, with a second route and an interval
scripts/shipped_leak.py  the leak of four published strategies, measured on invented days
scripts/exercise_diff.py, docs/exercise-diff.md
                      an exercise: add a `diff` operator, with a script that checks the attempt
WRITEUP.md            the project on one page
LICENSE               MIT
```

## Walkthroughs

`docs/` holds one document per build step, written to be read in order.

| | |
| --- | --- |
| `02-lexer.md` | Tokens, durations as whole nanoseconds |
| `03-parser-declarations.md` | The grammar for declarations and types |
| `04-parser-expressions.md` | Expressions, precedence, printing back |
| `05-types-and-checker.md` | Lag arithmetic and the checker's skeleton |
| `06-lag-rules.md` | The rules, and the written argument for them |
| `07-asof-and-grids.md` | `asof`, and why bars move in whole bars |
| `08-zscore-and-causes.md` | `zscore`, and tracking what caused a lag |
| `09-error-messages.md` | The final form of a rejection |
| `10-code-generation.md` | Python from a checked program, and the changed-future test |
| `11-bars-joins-and-zscores.md` | The rest of the generator, and four things the tests found |
| `12-one-real-day.md` | One real day, and what it showed |
| `13-thin-stocks.md` | The median stock, where the pipeline is nearly empty |
| `14-fill.md` | `fill`, the one function real data asked for |
| `15-demo.md` | The demo, and what a leak is worth |
| `16-enough-data.md` | A minimum count for windows, and `fill` from a second stream |
| `17-many-stocks.md` | Panels and universes: the types, and why the old rules carry over |
| `18-across.md` | Comparing stocks with `across`, building a universe, and a universe from the whole sample as a type error |
| `19-panels-that-run.md` | Generated pandas for many stocks, the rule about which rows exist, and five definitions that leaked |
| `20-real-stocks.md` | Two hundred real stocks, a definition real data corrected, and what a whole-day list of stocks is worth |
| `21-many-stocks-in-review.md` | Milestones 17 to 20 in one place: the idea, the arguments, what went wrong, and what can be claimed |
| `22-a-fairer-baseline.md` | The hindsight number against looser honest lists: the plan written first, the gap that closed, and what was withdrawn |
| `23-a-second-generator.md` | The code generator written a second time in Python, the test that holds the two together, and what writing it found |
| `24-a-package.md` | The Python compiler as a package: `pip install`, `hitherto.compile`, a command line that matches `htoc`, and an install test with no OCaml |
| `25-ci-and-no-ocaml.md` | Checks that run on every push, a check that needs no OCaml, and scripts that work with either compiler |
| `26-minmax-and-a-shipped-leak.md` | `minmax`, a leak from four published strategies, and a measurement whose own average looked ahead |
| `27-sums-of-its-own.md` | A newer pandas that rounds a bar's sum by what comes later, and a runtime that adds bars up itself |
| `28-a-leak-in-a-library.md` | A changed-future test of 355 indicators, a leak in finta's StochRSI, and what it does to a rule built on it |
| `29-full-universe-and-linter.md` | All 2,301 NASDAQ stocks on an 8 GB machine, the Python/pandas look-ahead linter, and version 0.1.0 |
| `30-polars-ml-and-ci.md` | Polars rules, cross-file helper tracing, ML split checks, JSON/SARIF output, pre-commit, and version 0.2.0 |
| `31-lsp-ewm-and-polars-backend.md` | Zero-dependency LSP server (`--lsp`), `ewm(s, halflife, mean \| std)`, Polars codegen backend (`--backend polars`), and version 0.3.0 |
| `32-jupyter-and-vectorized-polars.md` | Jupyter notebook (`.ipynb`) linting, vectorized Polars runtime (200-stock ITCH parity), and version 0.4.0 |
| `33-streaming-fn-lean-rust-bitemporal.md` | Live streaming backend (`--backend stream`), `fn`/imports, Lean 4 proof, SSA IR + Rust backend (`--backend rust`), bitemporal types (`as_of`), and version 0.5.0 |
| `34-rust-panels-math-conditionals-and-html-audit.md` | Full Rust panel/bitemporal backend, math & conditional intrinsics (`abs`/`log`/`exp`/`sqrt`/`sign`/`clip`/`gt`..`ne`/`where`), Lean 4 extensions, `self.*`/`[tool.hitherto]`/`--format html` linter upgrades, and version 0.6.0 |
| `35-oss-quant-audit.md` | 25-repo open-source quant/indicator/backtesting look-ahead audit (4,455 raw findings, 4 dynamically verified zero-FP upstream bugs) |
| `36-ocaml-incremental-backend.md` | Jane Street `Incremental` OCaml backend (`--backend ocaml`) with empty-batch cutoff pruning and 1.25M ticks/s `MSFT` ITCH benchmark |
| `37-cpp-backend-and-itchbook-bridge.md` | C++20 backend (`--backend cpp`), its checks, and a bridge that feeds `itchbook`'s `FastBook` into the generated `StreamEngine` |
| `38-ocaml-incremental-panels.md` | Panels, universes, `top` and `across` in the OCaml `Incremental` backend, and version 0.7.0 |
| `39-live-across.md` | Watermarks in the Python streaming backend, so `top` and `across` release each bar as soon as it is complete |
| `40-purged-cv.md` | `PurgedSplit` and `reach`: cross-validation folds purged by how far the program's labels read ahead and its features read back, checked by changing each test fold's data |
| `41-rolling-from-own-rows.md` | Trailing rolling sums, means and spreads worked out from each window's own rows, so k-fold is exact to the bit and a value does not depend on where the data starts |
| `42-paired.md` | `paired`: covariance, correlation and beta of two series over one window, its lag and row rules, betas on the 200-stock day, where one-second returns show the Epps effect, and versions 0.8.0 and 0.9.0 |
| `43-own-rows-in-rust-and-cpp.md` | The same own-rows arithmetic in the Rust and C++ backends, which now match pandas to the bit on trailing sums, means and spreads |
| `44-betas-that-come-late.md` | Why high-frequency betas of the 200 stocks are low (they follow the index late, which a Hayashi-Yoshida covariance does not fix), and a Dimson beta written with `paired` and `shift` |
| `45-live-panels-in-ocaml.md` | Watermarks and live mode in the OCaml `Incremental` backend, releasing `top` and `across` bars on the same push as the Python streaming backend |
| `46-live-panels-in-cpp.md` | Watermarks and live mode in the C++20 backend for panels and universes, releasing `top` and `across` bars on the same push as the Python streaming backend |
| `47-runtimes-in-the-package.md` | `pip install hitherto` carries the C++, Rust and OCaml runtimes, `hitherto --runtime-dir` says where, and the install check builds C++ and Rust output against them, and version 0.10.0 |
| `48-every-operator-in-every-backend.md` | Every operator in Rust and C++20 and every `where`/`clip` mix in every backend checked against pandas, the nine bugs that turned up (centred windows, a repeated input in the streaming backend, `clip` with crossed bounds, names), and 40 planted bugs |
| `49-live-panels-in-rust.md` | A live `StreamEngine` in the Rust backend, ported from the C++20 one, releasing `top` and `across` bars on the same push as the Python streaming backend, and a gap in the C++ check it found, and version 0.11.0 |
| `50-late-rows.md` | A lateness in all four live engines: rows up to that late are held and put back in time order, later ones refused, checked against pandas, the in-order run and a model of the buffer, on invented panels and the real 200-stock day, and version 0.12.0 |
| `51-eight-real-days.md` | Seven more real days of 200 stocks, exported from the tapes already on disk, every real-day check (`diff_panel`, the beta checks, the C++, Rust and OCaml live engines with and without late rows) run on all eight, the hindsight-list measurement of docs/22 on all eight, and the three single-stock days exported again, where the hand-written spread had fallen behind the runtime |
| `52-a-raw-itch-day-live.md` | A whole raw NASDAQ ITCH day through itchbook's parser and book into a C++20 live engine for every symbol, with no tape or Parquet in between, on all eight days: the inputs identical to the exports and the features identical to pandas for every exported symbol, the time it takes, an invented ITCH day that meets every export rule the real days never bring up, and twelve planted bugs |
| `53-where-a-stream-stops.md` | A leak the compiler accepted: a plain stream's bars ran to its own last row, so `asof(c, bar(s, 1s, count))` read a stale count wherever s would never trade again. Every bar now runs to a moment worked out from the end of the sample, in all six backends and the reference; the changed-future test no longer holds each stream's end fixed; an older gap where Rust and C++ ran the bars of a shifted panel two bars short of pandas; and a bug the rule exposed in the Python live engine, which let a pair hold back for a push on a stock new to one side, and version 0.13.0 |
| `54-robots-latency-is-a-lag.md` | A robot policy's inputs declared with their delays, two refused robot programs, the changed-future test with latency, `hitherto.robot.check_delta_timestamps` for LeRobot frame offsets and `audit_lerobot` for a dataset's timing, run on 51 simulated teleoperation datasets |
| `55-robots-policy-configs.md` | The frame offsets LeRobot's training script builds from a policy's config, modelled for 18 of LeRobot 0.7.1's 31 policy types and checked against LeRobot's own code; every one of them reads its cameras and state at the current frame, so any input latency leaks; `scripts/check_policy_config.py` checks a policy's config.json before training |
| `56-robots-train-on-aligned-data.md` | Training stock LeRobot on latency-correct data: an aligned copy pairs each action with observations d frames older; `hitherto.robot.audit_aligned` and `scripts/audit_aligned.py` check what a copy actually pairs and its metadata, and `scripts/lerobot_check_aligned.py` confirms it through LeRobot's own loader |
| `57-proving-the-operators.md` | The loops of the Rust runtime for backward `asof`, `rolling`, trailing `min` and `max`, `bar`, expanding `zscore` and `minmax`, `ewm`, the join of `paired` the walk of `across` and `top` and `as_of`, modelled in Lean and proved to look no further than their rules say; look-ahead freedom for whole programs built from them with nothing assumed about an operator; a check that runs the models against the Rust; a fault the first model showed, Rust and C++20 programs that took inputs out of order, where `asof` read the future; a leak the compiler accepted, `as_of` on a clock moved later, found by asking for the theorem and now refused; a second one in `where` and `clip` on panels, found by random programs; and a draft contract for `asof` in Rattle, its mathematics checked and its program not |
| `58-auditing-any-function.md` | `hitherto.audit` and `hitherto --audit`: any Python function run on a changed future, in three ways, with what it cannot test kept apart from a pass; checked against random programs whose lags the type checker knows and against the 355 indicators of the leak hunt, and version 0.15.0 |

## Licence

MIT, see [LICENSE](LICENSE). The NASDAQ market data is not part of this repository and is not covered by this licence.
