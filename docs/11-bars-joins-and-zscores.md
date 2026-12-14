# Milestone 11: bars, joins and z-scores in Python

This is the walkthrough for day 11 of the build plan. Day 10 generated Python for half the language. This milestone does the other half: `bar`, `asof` and `zscore`. With them the target program compiles, and its Python runs from source text to features on invented data. Every function in the language can now be generated, so the generator has no error left to report.

It is also the first milestone where the tests found real problems on their first run. There were four, and they are the most useful part of this document.

## The target program, compiled

`htoc examples/pipeline.hto` now prints:

```python
def run(mid, flow):
    mid = hto_rt.as_stream("mid", mid, bar=None)
    flow = hto_rt.as_stream("flow", flow, bar=None)
    mid_1s = hto_rt.bar(mid, pd.Timedelta("1s"), "last")
    ret_1s = mid_1s / mid_1s.shift(freq=pd.Timedelta("1s")) - 1
    vol_60 = ret_1s.rolling(pd.Timedelta("1min"), closed="right").std()
    flow_1s = hto_rt.bar(flow, pd.Timedelta("1s"), "sum")
    momentum = ret_1s.rolling(pd.Timedelta("30s"), closed="right").mean() / vol_60
    imbalance = flow_1s.rolling(pd.Timedelta("10s"), closed="right").sum()
    fwd_ret = mid_1s.shift(freq=-pd.Timedelta("5s")) / mid_1s - 1
    return {
        "features": {"momentum": momentum, "imbalance": imbalance},
        "labels": {"fwd_ret": fwd_ret},
    }
```

`python3 scripts/demo_synthetic.py` compiles that, invents ten minutes of mid-price updates and trades, runs it, and prints the result. The data means nothing. The point is that the whole chain works.

## Three functions in the runtime module

Shifts and windows are written straight into the generated code as pandas calls. These three go through `runtime/hto_rt.py` instead. Each is a few lines of pandas with several arguments that all have to be right, and it is better to get them right once, with a comment saying why, than to print them at every use.

**bar.** A bar is a pandas resample with three arguments that matter. `closed="right"` makes the bar stamped T cover the rows after T minus the width, up to and including T. `label="right"` stamps it with its end. `origin="epoch"` puts the bars on whole multiples of the width counted from one fixed moment, so two streams barred at the same width always line up, which is what "the same grid" has meant since day 7.

Asking for `at_start` changes one argument, `label="left"`. The bar holds the same rows and carries the timestamp of its start. That one word is the mislabelled-bar leak from day 1: the value at T is not known until T plus the width.

There is one row for every bar from the first row of the input to the last, whether or not anything falls in it. An empty bar has a count of zero and is missing for every other aggregation, including `sum`. That keeps one rule for all aggregations in all three places they are used.

**asof.** `asof(a, b)` is `b.reindex(a.index, method="ffill")`: the timestamps of `a`, and at each one the value of the latest row of `b` at or before it. The forward form is the same call with `"bfill"`, which takes the next row at or after.

**zscore.** The expanding form is pandas' expanding mean and standard deviation, which at each row use the rows up to and including it. The full-sample form computes one mean and one spread from every row.

## What the tests found

### 1. Which empty bars exist depends on where the data ends

The first run of the leak test failed, on a program that did nothing but make bars. Times are shown here in seconds from the start of the data:

```
THE FUTURE LEAKED into `end_b`, which has lag 0 ns
  first run : [345s: 9.798, 350s: -6.689]
  second run: [345s: 9.798, 350s: -6.689, 355s: nan, 360s: nan, 365s: nan]
```

In the first run the input stopped at 350 seconds. In the second, rows were added after the cut, so the input ran on, and bars are laid out from the first row to the last. Three empty bars appeared at 355, 360 and 365, all before the cut. Their values are missing in both runs, and yet the rows exist in one run and not the other.

This is worth being exact about, because it is the kind of thing the project exists to catch. No value changed. What changed is whether a row exists, and the reason is that the sample ended sooner. A bar at time T exists exactly when T is not past the last bar of the data. Every bar row in a sample satisfies that, so the fact carries no information inside the sample. A system running live would emit the empty bar at 355 on the clock, with the same missing value.

So I treat it as an effect of where the sample stops and not as a look-ahead leak. The test now keeps each input ending at the same moment in both runs. That is a narrowing of the test, made on the day the test failed, so it is recorded here and in the list of limits. The claim from day 6 was argued for values, and for values it held on every row.

*Note added at milestone 53: the argument above was wrong. Whether a bar row exists carries no information to that stream alone, but a second stream that reads it, through `asof`, `fill` or arithmetic, gets a different value according to whether the row is there. `asof(c, bar(s, 1s, count))` said 0 or 1 at a moment before the cut according to whether `s` traded again later. Every stream's bars now run to a moment worked out from the end of the sample, and the test no longer keeps each input's end. `docs/53-where-a-stream-stops.md` has the case.*

### 2. A narrow bar over a long stream

A random program asked for one-nanosecond bars over twenty minutes of data. pandas tried to allocate 879 billion rows and the run died with a memory error.

The language allows that program, and it should. The runtime now counts the bars before making them and refuses above a limit, fifty million by default, with a message that states the width, the span and the count.

### 3. The z-score of a constant series was noise

The value test failed on a full-sample z-score of a stream that held one number, 4.212, twenty-eight times. The reference gave missing. The generated code gave about minus one.

The cause is rounding. Summed in floating point, twenty-eight copies of 4.212 give a mean of 4.212000000000001 and a spread of 9e-16 where both should be exact. Dividing one piece of rounding noise by another gives a number near one, in a column that looks like a perfectly good z-score.

This matters beyond the test. A stream that holds one value for a long stretch is common: it is what a forward asof returns between updates. The runtime now gives a series whose values are all the same a spread of exactly zero, so its z-score is missing. pandas makes the same exception for windows. It did not make it for a whole column.

### 4. The reference had the same flaw

With that fixed, the test failed again on an expanding z-score, and this time the reference was wrong. The stream held minus 7.081 over and over. Such a run has an exact sum, and the reference computed it exactly. Dividing that sum by the count then rounded, and the mean came out one unit in the last place away from the value. The reference reported a z-score of 0.96 for a constant series. pandas, with its exception for windows, correctly reported missing.

Both implementations were wrong, in different places, about the same thing. Neither error would have been found by reading either one alone. The reference now applies the same rule, and it is written into its definitions: values that are all the same have exactly that value as their mean and exactly zero as their spread.

## How it was checked

There are 138 expect tests. The new ones record the generated Python for each form of the three functions, the whole target program, and the fact that the three leak programs produce an error and no Python.

The reference interpreter gained the three functions, written as loops from their definitions. The hand-written programs gained every aggregation in bars stamped at either end, bars of bars, a seven-second bar that divides nothing evenly, both directions of asof, both modes of z-score, and the target program itself.

The test of the generated code ran on 410 programs per seed: the 22 hand-written programs on five data sets each, and 300 random ones.

| | Seed 0 | Seed 1 | Seed 2 |
|---|---|---|---|
| Rows of values compared with the reference | 113,566 | 123,192 | 116,819 |
| Rows before the cut that stayed identical | 54,799 | 58,294 | 59,021 |
| Outputs that changed after the cut | 1,062 of 1,378 | 1,047 of 1,400 | 1,062 of 1,368 |
| Late outputs whose leak showed when treated as features | 177 of 404 | 173 of 397 | 167 of 392 |
| Programs skipped as too long for the reference | 18 | 20 | 13 |

About three outputs in four change after the cut, where on day 10 nearly all did. An output that does not change gives the second run nothing to show on that side, so the test is doing somewhat less work per program than it was. The likely reason is that an input with no rows after the cut is now left alone, since its end is held fixed. I did not measure that.

Six larger batches were then run on the final code, seeds 7 to 12 with 3,000 random programs each. Across the six there were 18,660 programs, 2,262,217 rows of values compared, 1,037,841 rows before the cut that stayed identical, and 4,724 of 9,679 late outputs that showed their leak. A further 663 programs were skipped as too long for the reference. Inside the 18,660, ten had nothing compared: a division by zero either stopped both implementations or put an infinity into a window, where pandas goes its own way.

Eighteen more bugs were planted, eight in the generator and ten in the runtime module, making 187. The first full run caught 186 and missed one. The one it missed takes the rule for constant series back out of the runtime, which is the third finding undone. My check for that rule used the stream that had first exposed the problem, twenty-eight copies of 4.212. By then the runtime added its values up exactly, and for that particular stream an exact sum divided by the count gives 4.212 back with nothing left over. The spread came out as zero with the rule or without it, so the check passed on correct code and on broken code alike. It now also uses thirteen copies of minus 7.081 and three copies of 0.1, where the division still rounds, in both modes. A second full run, on the final code, caught all 187.

The ten runtime bugs are caught only by the test of the generated code, since the expect tests are OCaml and cannot see Python. Each of the eight generator bugs is caught twice, by an expect test and by the generated code.

As on day 10, one more experiment asks whether the leak test does any work that the comparison of values does not already do. The value comparison was switched off and ten of the new planted bugs were tried with only the leak test running, on seeds 0, 1 and 2. The outcome was the same on all three seeds.

| Planted bug | Reads the future? | Leak test alone |
|---|---|---|
| Every `zscore` generated as `full_sample` | Yes | Fails, as it should |
| An expanding z-score uses the whole sample | Yes | Fails, as it should |
| A bar stamped with its start when its end was asked for | Yes | Fails, as it should |
| An explicit `at_end` generated as `at_start` | Yes | Fails, as it should |
| A backward `asof` reads the next row | Yes | Fails, as it should |
| Every `zscore` generated as `expanding` | No, it is only wrong | Passes |
| A forward `asof` generated as a backward one | No, it is only wrong | Passes |
| Bars closed on the left | No, it is only wrong | Passes |
| An empty bar sums to zero | No, it is only wrong | Passes |
| Every bar aggregated with `last` | No, it is only wrong | Passes |

It fails on exactly the five that read the future and passes on the five that are wrong in some other way. That is the evidence that it measures the promise and not general wrongness.

## What this does and does not show

The leak test passes on the target program and on close to twenty thousand others, nearly all of them random. It is still an experiment on invented data.

The end of each input is held fixed between the two runs, for the reason in the first finding. A leak that worked only through where the data stops would not be seen.

All of it was run on Python 3.13 with pandas 3.0.5 and numpy 2.5.3. The third finding depended on how one version of pandas sums a column, and the fourth on how it treats a window, so other versions could behave differently in exactly these corners. As a first look at that, the three standard seeds and the seed 7 batch were run again on pandas 2.3.3 with numpy 2.2.6. They passed with the same counts, row for row. Two versions is still only two.

## Known limits

An empty bar is missing. Nothing carries the last value forward into it. For a mid-price that is questionable: in a second with no update the price has not gone anywhere. The language has no way to say "the last known value at each bar", and real data on day 12 will show how much that costs.

Which empty bars exist at the end of a sample depends on where the sample ends.

A spread that should be exactly zero is exactly zero only when every value is identical. A bar or window whose values differ by rounding alone can still give a tiny spread, and dividing by it gives a large number.

`first` and `last` in a window still call a Python function per row.

Nothing has been timed, and nothing has run on real data.

## Questions worth being able to answer

**Why does `bar` go through a runtime function when `shift` does not?**
A shift is one call with one argument that matters. A bar needs the closed side, the label side and the origin all set correctly, and a wrong one is a silent bug. Writing it once in a tested function is safer than printing it at every use.

**What is the difference between a bar stamped at its end and at its start, in the code?**
One argument: `label="right"` or `label="left"`. The rows in the bar are the same. Only the timestamp moves, and with it when the value appears to be known.

**The leak test failed on bars. Was that a leak?**
No value differed. Rows for empty bars existed in one run and not the other, because bars run from the first row of the data to the last and one sample ended sooner. It is an effect of where the sample stops, and the test now holds that fixed.

**Why was the z-score of a constant series wrong, and why does it matter?**
Rounding left a spread of about 1e-16 where it should be zero, and dividing by it produced values near one. A stream that repeats one value is common, so the result looked like data and was noise.

**What did the reference interpreter get wrong?**
The same thing in a different place. Its sum was exact and its division by the count was not, so its mean of a constant series was off in the last digit. The two implementations disagreed, which is how both errors were found.
