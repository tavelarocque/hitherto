# Milestone 26: minmax, and a leak that shipped

## What was fixed before the measurement

This section was written on 27 November 2026, after the operator was built and before the script that measures anything was written or run. It is left as it was written. Changes made afterwards are listed further down.

The folder `lookahead_bias` in `github.com/freqtrade/freqtrade-strategies` holds four trading strategies that the maintainers mark as reading the future. All four put an indicator on a scale from 0 to 1 with the smallest and largest value of the whole table of prices. One of them, Zeus, buys when a baseline of the price is below a small number on that scale.

The question is what that rule looks like when the scale is honest, and what the leak is worth where the truth is known.

The feature. One-minute bars of a price. The baseline is halfway between the highest high and the lowest low of the last 26 bars. `level` is `minmax` of the baseline, over the whole sample for the leaking form and over the rows so far for the honest one. Both come from one Hitherto program, the leaking one declared a `label`, since a `feature` of it does not compile.

The rule. Enter at a bar where `level` is below a threshold. Two thresholds: 0.05, chosen here as a round number, and 0.0128, the value published in the strategy's own buy parameters.

The outcome. The return of the bar's closing price over the next 30 bars.

Where the truth is known. 200 invented days. Each is a price that starts at 100 and takes 23,400 steps, one a second, each step a draw from a normal distribution with mean zero and standard deviation 0.01, with seeds 0 to 199. Nothing predicts the next step of such a price, so for any rule that only uses the past, the expected return after an entry is exactly zero. For each form and each threshold: how many of the 200 days have an entry, how many entries there are, and the mean return after an entry, taken as the mean over days of each day's mean, with its standard error across those days.

How it will be read. The honest form should be within two standard errors of zero at both thresholds. If it is not, something is wrong with the measurement and it will be said. The leaking form is expected to be positive, since a price near its lowest of the day can only go up from there. Its size is the answer, whatever it is.

One real day, as an anecdote and nothing more: the same on Apple on 30 December 2019, if that day has been exported. One day cannot show what a rule is worth.

A second route. Bars, baseline, both scales, entries and returns are worked out again in numpy without Hitherto, pandas windows or the runtime module, and must agree on every bar: the entries exactly and the returns to twelve decimal places.

The changed future. On the first invented day the price is replaced after each of 20 cut times with a different walk. Every `level` at a bar that ended by the cut must be unchanged for the honest form. For the leaking form the number of cuts at which a known bar changed is reported.

## Where the leak came from

After the compiler could be installed without OCaml, the next thing asked for was a leak in code that somebody else wrote and published. The place looked at was `freqtrade-strategies`, the public collection of example strategies for the freqtrade trading bot, at commit `f3340ce`. It has a folder named `lookahead_bias`, at `github.com/freqtrade/freqtrade-strategies/tree/main/user_data/strategies/lookahead_bias`, with four strategies and a note from the maintainers saying that they read the future and are kept as examples of it.

So the compiler did not discover this leak. The maintainers had already marked it. What was done here is narrower: the four files were read to see what the leak is, and it turned out to be one pattern four times. `DevilStra`, `GodStraNew` and `Zeus` each take a column, subtract its smallest value and divide by the distance from its smallest value to its largest, where smallest and largest are taken over the whole table of prices the backtest was given. `wtc` does the same through a library's scaler. A row early in the table is then scaled by a low and a high that had not happened yet.

Zeus is the plainest of the four. It runs on four-hour bars. It computes a baseline of the price, scales it that way, and buys when the scaled value is below a number, which its published settings put at 0.0128. Read aloud, that rule is: buy when the baseline is within about one percent of the lowest it will be anywhere in the data. It also scales a second indicator the same way and sells on it. Only the buying side is taken up here.

A text search of the other strategies in that repository for a column scaled by its own whole-table smallest and largest value found no further case. That is a search for one pattern in the text and not a proof that the rest are clean.

That repository is under the GPL and this one is under the MIT licence, so none of its code is copied here. The baseline is a standard indicator, halfway between the highest high and the lowest low of the last 26 bars, and `examples/leak_minmax.hto` writes it in Hitherto from that definition.

There is prior work and it should be named. freqtrade ships a command, `lookahead-analysis`, that looks for this kind of bias by running a strategy again on shortened data and comparing the signals. It works on the strategies as they are written, in Python, which Hitherto cannot do: a strategy has to be rewritten in Hitherto before the compiler can say anything about it. What the compiler adds is that it needs no run and no data, and that it refuses a feature whether or not the rule built on it ever triggers.

## The operator

The language could not write the pattern, so it got an operator for it. `minmax(s, expanding)` puts each value on a scale from 0 to 1 using the smallest and largest of the rows up to and including its own. `minmax(s, full_sample)` uses the smallest and largest of every row. The rule for its type is the rule `zscore` already had: the expanding form leaves the lag alone, and the full-sample form has lag `future` and records itself as the cause. The checker now has one function, `scaled`, for both operators, in both compilers. On a panel each stock is scaled against its own rows.

```
leak_minmax.hto:20:17: error: feature reads the future
  feature `level` has lag `future`, and a feature needs a lag of zero or less
  cause : minmax(..., full_sample) at 20:17 uses the whole sample
  hint  : use `expanding`
```

Where the smallest and largest are the same there is no range, and the result is missing. That includes the first row of the expanding form, and a series that never moves. The runtime has no line for this case. A value with no range around it is the smallest value itself, so the division is zero over zero, which pandas makes a missing value. The first version did have two lines guarding the case. Writing bugs to plant in them showed that removing either guard changed nothing, so the guards were removed and the by-hand test of a flat series was kept.

## What the measurement said

The check written into the plan failed on the first run.

The plan said the honest rule should average a return within two standard errors of zero, with the average taken as the mean over days of each day's mean. At the threshold of 0.05 the honest rule came out at +0.1515% with a standard error of 0.0223%, which is almost seven standard errors. At 0.0128 it came out at +0.1481% with 0.0229%. An honest rule on a price that nothing can predict appeared to make money.

The plan also said what to do in that case: something is wrong with the measurement, and say so. Something was, and it was the plan's own statistic. The rule is honest and the price cannot be predicted. The average was the problem.

Here is the argument, on the smallest case that shows it. Take a day with at most two entries. The rule enters once. If the price then falls, it is at a new low, so the rule enters a second time. If the price rises, it does not. Each entry is followed by a move of +r or -r, each with probability one half, whatever came before.

Half the days go up after the first entry. Such a day has one entry with a return of +r, so its mean is +r and its total is +r.

A quarter of the days go down and then up. Such a day has two entries with returns -r and +r, so its mean is 0 and its total is 0.

A quarter go down twice. Such a day has two entries with returns -r and -r, so its mean is -r and its total is -2r.

The mean of the days' totals is

    (1/2)(+r) + (1/4)(0) + (1/4)(-2r) = 0,

as it must be for a rule that cannot see ahead. The mean of the days' means is

    (1/2)(+r) + (1/4)(0) + (1/4)(-r) = +r/4.

The second is positive although no entry has an expected return other than zero. The reason is in the last case. On a day that keeps falling the rule enters more often, so that day's losses are divided by a larger number. A day's mean divides by the number of entries in the day, and nobody knows that number until the day is over. The plan's statistic weighted each entry by something from its future. It was a look-ahead in the evaluation, in a document about look-ahead, and no type in this language could have caught it, because it is not in a feature.

In the run this shows directly. Across the 200 days, the number of entries in a day and that day's mean return have a correlation of -0.75 for the honest rule at 0.05.

The statistic was replaced by the one the argument points to, before it was computed: the day's total. A day's total is a sum of returns, each unknown when its entry was chosen, so for an honest rule its expectation is exactly zero, and the days are independent draws of it. The table reports the return per entry, which is all the totals over all the entries, with a standard error that treats a day as one draw, and the t of the days' totals against zero. The plan's statistic is kept in the last column so that the failure stays visible.

| threshold | scale | days entered | entries | return per entry | standard error | t of totals | mean of days' means |
|---|---|---|---|---|---|---|---|
| 0.05 | rows so far (honest) | 180 | 16,722 | -0.0094% | 0.0167% | -0.55 | +0.1515% |
| 0.05 | whole sample (leak) | 169 | 3,545 | +0.3592% | 0.0184% | +14.23 | +0.3814% |
| 0.0128 | rows so far (honest) | 179 | 14,321 | -0.0125% | 0.0177% | -0.69 | +0.1481% |
| 0.0128 | whole sample (leak) | 158 | 1,266 | +0.3913% | 0.0230% | +10.92 | +0.4036% |

By the totals the honest rule is where it should be, within one standard error of zero at both thresholds. The leaking rule makes +0.36% per entry at 0.05 and +0.39% at the strategy's own 0.0128, on a price that has nothing in it to find. For scale, a 30-minute move of this invented price has a standard deviation of about 0.42%, so the leak is worth most of one typical move on every trade. All of it comes from knowing where the bottom of the day will be.

Two things in the table should not be over-read. The honest rule enters far more often than the leaking one, because early in a day the range so far is small and the price is often at the bottom of it. And the numbers are for this invented price, one-minute bars and a hold of 30 bars. They say what the pattern is worth there. They are not a backtest of Zeus, which trades four-hour bars of real coins and has its own exit, and they say nothing about how far its published results were inflated.

With the first day's price replaced after each of 20 cut times, the honest scale never changed at a bar that had already ended. The leaking scale changed at such a bar for 13 of the 20 cuts. It does not change every time because the replaced future has to set a new low or a new high for the day before any earlier value moves.

On Apple on 30 December 2019 the honest rule at 0.05 entered 43 times with +0.29% per entry and the leaking rule 26 times with +0.46%. That is one day, on which the honest rule looks profitable too, and it is here only to show that the program runs on real data. It cannot show what either rule is worth.

## Changes made after the plan was written

The statistic for the mean return was replaced as described above, after the first run and because of it. The standard error and the t went with it.

The script also fails if the leaking rule is not more than two standard errors ahead by its totals. That check was added after seeing that it is, so it guards the script against later breakage and is not evidence of anything.

Times inside the script are whole nanoseconds since the start of the day. The first draft used seconds and was changed before the first run, since the real day has rows between seconds.

The thresholds, the number of days, the seeds, the size of a step, the 26 bars, the hold of 30 bars, the cut times and the second route are as the plan had them.

## What the tests found

One planted bug was missed. The generator has a list of operators whose result still counts as made from a panel when its input was, which decides where the bars over it stop. With `minmax` taken out of that list in the OCaml generator, every check passed, because no test put a bar over a `minmax` of a stream made from a panel. There is now an expect test for exactly that, and a line for it in a fixed program that both generators compile and that runs against the reference.

Five older planted bugs pointed at text that this milestone changed. A planted bug that cannot be applied counts as not caught, so the run would have failed on them. They were pointed at the new text and tried again.

The two guards in the runtime that turned out to do nothing are described above.

## The first run on GitHub

While this milestone was being built, the checks of milestone 25 ran on GitHub for the first time, and the run failed. The public page for it shows one error, in the job with both compilers. Milestone 25 had said plainly that the workflow had only been rehearsed on this machine, and this is what that was hiding.

The error is at that job's last step, `scripts/check_package.py`. The log is not readable without signing in, but the public page gives the step and the line, and a fresh clone of the public repository reproduced it here once pip was run without this machine's settings:

```
pip installed ['__pycache__', 'bin', 'hitherto', 'hto_rt.py'], and it should be the package, the runtime module and the command
```

The install was correct. The test was wrong. It lists what pip put in an empty folder and wants exactly three things. pip compiles what it installs, and the compiled copy of the runtime module goes into a `__pycache__` folder beside it. This machine has a file, `/etc/pip.conf`, that tells pip not to compile, so that folder never appeared here, in any of the rehearsals. The test now leaves `__pycache__` out of the list, and it was run both ways, with pip compiling and not.

Both jobs were then rehearsed again on a copy of this milestone's tree with nothing in it that git does not hold, no exported data and no build, with pip compiling. Every step of both passes there. That is still a rehearsal. Whether the run on GitHub is green is known only after the next push.

`pip install git+https://github.com/tavelarocque/hitherto` into an empty environment works, and a program compiled and run from there gives the right values and the right refusal.

## A newer pandas

That install brought something else with it. With no version asked for, pip chose pandas 3.1.1, which came out after the versions this project was tested on, and on 3.1.1 the test of the promise fails:

```
THE FUTURE LEAKED into `end_a`, which has lag 0 ns
```

`end_a` is `bar(a, 2s, mean)`. One bar out of 57 differed between the two data sets, in the sixteenth digit: -0.13229999999999972 against -0.13229999999999986. The ten rows in that bar are the same in both data sets, in the same order. What differs is later: the second data set has missing values after the cut and the first has none.

That turned out to be the whole cause. On pandas 3.1.1 a grouped sum is added up one way when the series has no missing value anywhere, and another way when it has at least one, and the two ways round differently. The smallest case found:

```
rows = [-1.533, 7.881, -3.354, -6.015, -8.62, -1.021, 3.899, 0.404, 0.42, 6.616]
pd.Series(rows + [1.0]).groupby([0] * 10 + [1]).sum()[0]     # -1.3229999999999973
pd.Series(rows + [np.nan]).groupby([0] * 10 + [1]).sum()[0]  # -1.3229999999999986
```

The sum of the first group changes with a value in the second group. On pandas 3.0.5, 3.0.6 and 2.3.3 both lines give -1.3229999999999986, which is also what adding the ten numbers left to right gives. A resampled sum or mean goes through the same code, so on 3.1.1 a missing value late in the day can move the last digit of a bar earlier in the day.

Nobody trades on the sixteenth digit. But the claim tested here is that a feature's rows known by a cut are identical whatever comes after, and on 3.1.1 they are not, so the claim is not made for 3.1. The package now asks for pandas below 3.1, and with that an install today gets 3.0.6, on which the tests of the generated code on invented data pass.

This is a statement about what was measured on these versions. Whether it is intended in pandas, or already reported, was not established. One web search did not turn up a description of it, which is not much of a search.

The right repair is in the runtime: a bar's sum should be computed in a way that depends on the bar's own rows and nothing else, and not be left to whatever pandas does. That changes the last digit of results that are compared exactly with hand-written pandas on 31 million real rows, so it is a milestone of its own and was not attempted here.

## What was checked

All of it on 27 November 2026, on the tree of this milestone, on one Linux machine with OCaml 4.14.1, Python 3.13 and pandas 3.0.5 unless another version is named.

- 197 expect tests pass, 8 more than before: five in the checker's tests, the example's refusal among them, and three in the generator's.
- The two tokenizers, the two parsers and the two type checkers agree on 11 example files and 3,000 random programs on each of seeds 0, 1 and 2. The random programs now write `minmax` about as often as `zscore`. The checkers accept 1,163, 1,210 and 1,175 of them and refuse the rest across 70, 69 and 69 kinds of error.
- The two code generators write the same Python to the character on 2,689, 2,780 and 2,707 accepted programs (2,387,718, 2,462,753 and 2,420,777 characters) and refuse 3,374, 3,283 and 3,356 with the same message. All 42 forms of generated code appear, `hto_rt.minmax(` among them.
- The generated code agrees with the reference interpreter and passes the changed-future test with 300 programs on each of seeds 0, 1 and 2: 164,081, 154,739 and 169,985 rows of values for single streams and 96,631, 117,348 and 86,360 for panels. The same on pandas 2.3.3, and seed 0 on pandas 3.0.6. `minmax` has a test by hand as well: a stream with a missing value and a repeated largest value, a flat series, and a panel.
- `scripts/shipped_leak.py` prints the table above, digit for digit, with either compiler, on pandas 2.3.3, 3.0.5, 3.0.6 and 3.1.1, and with numpy 2.2.6, 2.5.3 and 2.5.5.
- The real-data checks are unchanged: three symbol-days, and all 31,363,813 rows of the day of 200 stocks against the version written by hand. The fairer baseline prints what it printed in milestone 22.
- 534 planted bugs, 42 more than before: 16 for `minmax` in the OCaml compiler and the runtime, 5 in the Python generator, 4 in the Python checker and 17 in `scripts/shipped_leak.py`. One full run with `--first` caught all 534 in 34 minutes 58 seconds. Two files changed after that run, the install test and the pandas requirement, and the 24 bugs that those could affect were run again on the final tree, with pip compiling and with it not: 24 of 24 both times.

## Limits

The measurement is of a pattern on an invented price. It is not a backtest of any published strategy.

The leak was already known and marked by the people who published it. The compiler was not pointed at their code and could not have been.

`minmax` on a panel scales each stock against its own rows. Scaling across stocks at one moment is `across`, which has no minmax mode.

The pandas requirement in `pyproject.toml` is a statement and has no test. Nothing here stops someone from running the generated code on pandas 3.1 by hand.

The checks on GitHub have run once and failed. The cause is fixed here and rehearsed, and that is all that can be said until they run again.
