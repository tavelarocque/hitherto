# Milestone 27: sums of its own

## What broke

Milestone 26 ended with a restriction: the package would not install with pandas 3.1. A fresh install had picked pandas 3.1.1, and on it the test of the promise failed. One bar of `bar(a, 2s, mean)` came out as -0.13229999999999972 in one run and -0.13229999999999986 in another, with the same ten rows in the bar both times. The only difference between the runs was later in the data, where the second had missing values and the first had none.

The cause was in how pandas adds a group up. On 3.1.1 it goes one way when the series has no missing value anywhere and another way when it has at least one, and the two round differently:

```
rows = [-1.533, 7.881, -3.354, -6.015, -8.62, -1.021, 3.899, 0.404, 0.42, 6.616]
pd.Series(rows + [1.0]).groupby([0] * 10 + [1]).sum()[0]     # -1.3229999999999973
pd.Series(rows + [np.nan]).groupby([0] * 10 + [1]).sum()[0]  # -1.3229999999999986
```

The first group's sum changes with a value in the second group. A resampled sum or mean is the same code, so a missing value late in a day moves the last digit of a bar early in it. The promise this project tests is that a feature's rows known by a cut are identical whatever comes after. On 3.1.1, with the sums left to pandas, they were not.

Holding pandas back was the quick answer. This milestone is the real one: the runtime adds a bar up itself.

## What the runtime does now

Three aggregations of a bar round: the sum, the mean and the standard deviation. The other five, the count, the largest, the smallest, the first and the last, pick a value or count rows, and no rounding comes into them. So those five are still pandas', and the three are worked out in `runtime/hto_rt.py`, from the bar's own rows, in their order, and from nothing else.

Which bar a row is in comes from whole-number arithmetic on its timestamp: with times in nanoseconds since the epoch and a bar of width w, a row at time t is in the bar that ends at the smallest multiple of w that is not below t. The runtime counts the rows it gives each bar and compares the counts with pandas' own count of the same bars. If they ever differ it stops and says the fault is its own.

The sum is Kahan's. Beside the total s it keeps c, what the last addition lost to rounding. For each value x, in order:

    y = x - c

The value, less what was lost last time.

    t = s + y

The new total, as the machine rounds it.

    c = (t - s) - y

What was really added is t - s. What should have been added is y. The difference is what this addition lost, and it is taken off the next value.

    s = t

The mean is that sum over the number of values. A bar whose values are all the same has exactly that value as its mean, as before.

The standard deviation is Welford's. It keeps the mean m and q, the sum of squared distances from the mean, and n, how many values there have been. For each value x:

    n = n + 1
    d = x - m

The distance from the mean before this value moves it.

    m = m + d / n

The mean, moved.

    q = q + d (x - m)

The distance before the move times the distance after it. Summed over the bar, that is the sum of squared distances from the final mean.

At the end the spread is the square root of q / (n - 1), and missing when the bar has fewer than two values. When every value in a bar is the same, d is zero at every step after the first, so q stays exactly zero.

## Why these two methods

They are what pandas itself used for grouped sums and spreads up to 3.0. That choice was made so that nothing already measured would move, and it was checked and not assumed. On 37,005 invented bars, with missing values, repeated values, infinities and four widths among them, the runtime's sum, mean and spread are identical to the last digit to what pandas 2.3.3, 3.0.5 and 3.0.6 make of the same bars. On pandas 3.1.1 the spreads are still identical and 1,036 of the sums and means differ in their last digits, which is the fault this milestone is about.

On real prices it is the same. On the three symbol-days of mid-quotes, at one-second and one-minute bars, all 214,080 sums, means and spreads equal pandas 3.0.5's own. On 3.1.1, 3,029 of them differ, by at most 1.5e-11 on sums of a few thousand dollars. This was measured once, by a script that is not in the repository.

Kahan's sum is not the exactly rounded sum. For the ten rows above it gives -1.3229999999999986 and the exact sum, rounded once, ends in 88. That is not what is being promised. The promise is about what a value depends on, and a bar's sum now depends on the bar.

## Two ways of doing the same arithmetic

Done one bar at a time in Python, this would be slow on a day of one-second bars. So the runtime works across bars: at step k it adds the k-th value of every bar that has one, as one array operation. The arithmetic inside each bar is still its own values in their own order.

That is quick when there are many bars and slow when there are a few very long ones, since each step is an array operation over a handful of numbers. So when fewer than 64 bars are still being added to, the runtime finishes them one value at a time in plain Python. The two ways do the same additions in the same order, and must give the same digits. The test runs every case three times, with everything done the quick way, everything the plain way, and the mixture, and requires all three to be identical.

## The test that was missing

The random programs already change the data after a cut, and missing values are among the changes. They did catch this on 3.1.1, but only because one data set happened to have no missing value in it before the change and seven after. Whether a data set has one is left to chance there, and when it has one before the cut both runs take pandas' second road and nothing shows.

So there is now a test aimed at it: `check_a_gap_later_changes_nothing` in `scripts/diff_emit.py`. One program uses every function that adds anything up: bars with each aggregation, rolling sums, means and spreads, the expanding z-score and minmax, an as-of join, a fill, and for a panel of five stocks the same plus every way of comparing across stocks. The first data set has no missing value anywhere. The second is the same except that some values after the cut are missing. Every row of every feature at or before the cut must be the same to the last digit, on twelve data sets.

On pandas 3.1.1 with the sums left to pandas this test fails at once, on `bar_mean`. With the runtime adding bars up it passes, on 3.1.1 as on the older versions. The rolling windows and the comparisons across stocks, which are still pandas' and numpy's own arithmetic, pass it on 3.1.1 too. That says they do not have this fault on that version. It does not say what the next version will do.

## What it costs

On two million rows, adding the bars up takes 0.2 to 0.4 seconds, at any width from a second to two hours, where pandas alone takes 0.03. The day of 200 stocks runs in 8.3 seconds where it ran in 6.9. A day of one stock went from about 11 milliseconds to about 12.

## The checks on GitHub

The run on the commit of milestone 26 was green, so the install test that failed the first run is fixed there as well as here.

The workflow now runs the job with both compilers four times: on pandas 2.3.3, 3.0.5 and 3.1.1, and on whatever pip picks that day. The last can go red with no change in this repository, when a new pandas does something new. That is what it is for. The first anyone knew of 3.1 was a fresh install by hand, and it should have been a red mark. The job with no OCaml gained pandas 3.1.1 as a fifth combination.

The package asks for pandas 2.3 or later again, with no upper limit.

## Planted bugs

Nineteen bugs were planted in the new code: the rounding lost added on where it should be taken off, each of the two ways forgetting what the other had done so far, a mean left as a sum, an empty bar given a sum of zero, a spread divided by the wrong count, a row on a bar's edge put in the next bar, and others of that kind. All are caught, by the test that compares the runtime's bars with pandas' own and its quick way with its plain way.

One of the nineteen cannot be caught on the machine this was built on. "A bar's sum is left to pandas" changes no digit on pandas 3.0.5, since pandas there adds up as the runtime does. On pandas 3.1.1 it is caught. The script that plants the bugs asks pandas the ten-row question first and leaves that bug out where the answer is the old one, saying so, as it already does for one other bug that depends on the version.

An older planted bug pointed at a line this milestone moved, and was pointed at the new one.

Another older one was missed in the first full run. It turned an empty bar's sum from missing into zero in a line that the new code had left with nothing to do: that line was now reached only by a series with no rows, which has no bars. The line was removed, and the bug with it, since one of the nineteen does the same thing where it now matters. The full run was then done again.

## What was checked

All of it on 27 November 2026, on the tree of this milestone, on one Linux machine.

- 197 expect tests pass. No OCaml changed, and neither compiler changed: the generated Python is character for character what it was.
- The tokenizers, parsers, type checkers and code generators agree on 3,000 random programs on each of seeds 0, 1 and 2, with the counts of milestone 26.
- The generated code agrees with the reference interpreter and passes the changed-future test with 300 programs on each of seeds 0, 1 and 2, on pandas 2.3.3, 3.0.5 and 3.1.1, with the value rows of milestone 26: 164,081, 154,739 and 169,985 for single streams and 96,631, 117,348 and 86,360 for panels. Seed 0 on pandas 3.0.6 as well.
- The runtime's bars: 37,005 of them identical to pandas' own on 2.3.3, 3.0.5 and 3.0.6, and within rounding of them on 3.1.1, where 1,036 differ in their last digits. The quick way and the plain way identical everywhere.
- A missing value after the cut, in data with none before it: nothing known by the cut changes, on all three versions.
- The real-data checks pass on pandas 2.3.3, 3.0.5 and 3.1.1: on the three symbol-days the largest difference from the version written by hand is 0 for every program, and on the day of 200 stocks all 31,363,813 rows agree with it. On 2.3.3 and 3.1.1 the day of 200 stocks was run in its shorter form, with fewer cuts. Those runs were on the tree before the one line with nothing to do was removed. On the final tree the three symbol-days were run again in full on 3.0.5, and the rest in their shorter form on 3.0.5 and 3.1.1.
- Every step of the job with both compilers was run here on pandas 3.1.1 with pip compiling, and the job with no OCaml as well.
- 552 planted bugs. One full run with `--first` on pandas 3.0.5, on the final tree, ran 551 of them and caught all 551 in 37 minutes 39 seconds. It left out "a bar's sum is left to pandas", for the reason given above. That one was then run on pandas 3.1.1 and caught.

## Limits

The real-data checks could not have shown this fault and are weak evidence that it is fixed. The only thing the real-data programs add up in a bar is signed share counts, which are whole numbers, and whole numbers add up the same in any order. The evidence here is invented data and the one-off comparison on real prices described above.

Rolling windows, the expanding z-score and the comparisons across stocks still use pandas' and numpy's own arithmetic. They passed the new test on pandas 3.1.1. A later version could do to them what 3.1 did to grouped sums, and the job that installs the newest pandas is there to say so when it happens.

A rolling window's sum already depends on rows from before the window, through what pandas carries along as it slides. That is the past and not the future, so it breaks no promise here, but it means a rolling value is not a function of its own window alone.

The runtime's sum is about ten times slower than pandas' for that one step.

The new workflow has not run on GitHub. Remote tools may not write under `.github`, so the file has to be put in place by hand before it does.
