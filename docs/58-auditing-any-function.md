# Auditing any function

Hitherto checks programs written in Hitherto. Most feature code is not. `hitherto --lint` reads pandas source for patterns that look ahead, but it can only know the patterns it was told, and it cannot see into a library. The leaks found so far in code this project did not write, and the two found in its own compiler in docs/57, came from something else: run the code twice, on data that agree up to a moment and differ after it, and see whether an earlier row moved.

That test was in this repository four times over and in the package not once. `hitherto.audit` is that test for any function:

```
import hitherto

report = hitherto.audit(build_features, prices)
print(report.text())
report.raise_if_leaky()      # in a test suite
```

`build_features` takes a table and gives one back. What it does inside, pandas, numpy, a library or a model, is never read. From a shell:

```
hitherto --audit features.py:build_features prices.csv --time date --symbol ticker --label fwd_ret
```

The exit code is 0 if nothing was found, 1 if something was or if nothing could be tested, and 2 if the command makes no sense. The command imports and runs the file it is given.

## What it does

It picks up to fifteen moments T: three near the start of the data and twelve spread over the rest (`cuts=` changes that). For each it changes what comes after T, runs the function, and compares every row stamped T or earlier with the first run. The later data are changed in three ways:

| Change | The later rows | Finds |
|---|---|---|
| `values` | get other values, three times larger in one run and three times smaller in another | leads, centred windows, scales over the whole table, warm-ups filled from behind |
| `end` | are not there | whatever counts or looks for the last row, stocks kept because they lasted |
| `gaps` | half are missing, and half of the stocks never trade again | which stocks survive, when the last day is the same for all |

The three are not alike. A flag for "still trading at the end of the table" reads no later value at all, so changing the values shows nothing, and it is as much a leak as `shift(-1)`. The report says when only the last two saw a leak.

A changed row takes the values of a row drawn from the same stock, times one factor for the whole row. So a high stays above a low, and a word or a small whole number is only ever replaced by one that occurs.

For each column that moved the report gives one real example, how far ahead it was seen to read, and whether that distance is fixed, is the whole table, or is only a matter of the first rows:

```
z reads the future
  found   : with the data after 2021-05-26 changed, its value at 2020-01-01 went from 1.8021 to -0.120626
  reach   : the rest of the table: 512 of 512 earlier rows changed
```

## What it will not call a pass

A test that cannot fail says nothing, so three things are kept apart from "no leak found":

- A column that did not react to any change, not even after the change, was not tested. A weekday is like that. So is every column of a function that ignores its argument and reads a file.
- A column with no value before any of the moments was not tested.
- A column that differs between two runs on the same data cannot be tested until its random seed is fixed.

If no column was tested, `report.ok` is False.

## What it is not

It is a test on one table, at a few moments. A leak that needs a rare event to show may not show. It takes a row as known at its stamp: a table whose rows are stamped before they were known, such as a daily bar stamped at midnight, passes, and is late all the same. For that the lag has to be declared, which is what the language is for. A model fitted on a fixed period and applied to the same period will be reported, and rightly.

## How it was checked

`scripts/check_audit.py`:

1. Eleven functions with a known leak. Each has to be found with the right reach, the right number of steps where there is one, by the right changes, and with an example that is true of the function's own output. Eight honest features have to be left alone, and so do weekly bars stamped at their end. Then stocks in a long table, as an index level and as columns, and two tables joined with `merge_asof`, backward and to the nearest.
2. Random Hitherto programs, compiled to pandas. The type checker knows the lag of every output, and `audit` is told nothing of it. On 150 programs (seed 1) none of 247 outputs with a lag of zero or less was flagged. Of 114 with a lag above zero, 82 were. A lag is the most an output may read ahead, and some of these read less or are the same number throughout. Others only show at a few moments of these short, gappy samples: on 45 of the programs with 30 late outputs, 6 moments besides the first three found 19, 12 found 23 and 20 found 26. So the default went from 6 to 12, and where a miss costs more than time, `cuts` can go higher.
3. Twenty planted bugs in `audit`, all caught. Six of them were missed at first and one more after a later change, and the check gained a case for each.

It was also run on the 355 indicators of the five libraries in `leakhunt/`, once on 600 invented days, and compared with the results of `leakhunt/harness.py` from November. It found all nine indicators that moved there, `finta.STOCHRSI` among them. The libraries had moved on a little since (stockstats 0.6.16 and technical 1.8.0).

The first version did worse. It reported more than a hundred honest `pandas-ta` indicators, because it cut the table down to six rows, and `pandas-ta` gives back the table itself when there are too few rows for a window. That is no leak. `end` is no longer tried at the three earliest moments, and is not compared where the function gives back other columns altogether. A second version ignored any column that only one run had, and so no longer saw stocks kept because they lasted to the end; both cases are in the check now.

One more indicator came up, and it is a fault and not a leak: `finta.QSTICK` is documented as an average over the past days and gives back only the last 14 rows of the table. Called directly, the report notes that the function gives only its latest rows; through the harness, which puts missing values where rows are absent, it was reported. It was not looked for in finta's issues, and nothing has been reported.

## Version 0.15.0

Version 0.15.0 covers this and docs/54 to 57:

- `hitherto.audit` and `hitherto --audit`.
- `hitherto.robot`: sensor latency as a lag, and checks of LeRobot frame offsets, policy configs, dataset timing and aligned copies against it (docs/54, 55 and 56).
- The Lean proofs about models of the runtime's loops, and the checks that run the models against the Rust (docs/57). They are in the repository and not in the package.

The leaks found while writing the proofs were fixed in 0.14.0. No program that compiled under 0.14.0 is refused by 0.15.0, and the generated code is the same but for the version in its first line.
