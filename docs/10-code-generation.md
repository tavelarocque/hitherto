# Milestone 10: generating Python

This is the walkthrough for day 10 of the build plan. For nine days the compiler could only say yes or no. Now `htoc file.hto` prints a Python program, and that program runs. This milestone covers arithmetic, `shift`, `lead` and `rolling`. The other three functions, `bar`, `asof` and `zscore`, are day 11, so the target program still stops at its fourth line, this time in the generator and not the checker.

The interesting part of this milestone is the testing. Until now a test could only ask whether the checker computed the lag the rules say. From today the proofs of days 6 to 8 can be tested on code that runs.

## What comes out

A program such as:

```
input px : Stream[bar 1s, lag 0ms]
let ret = px / shift(px, 1s) - 1
feature mom = rolling(ret, 30s, trailing, mean)
label fwd = lead(px, 5s) / px - 1
```

becomes:

```python
import pandas as pd

import hto_rt


def run(px):
    px = hto_rt.as_stream("px", px, bar=pd.Timedelta("1s"))
    ret = px / px.shift(freq=pd.Timedelta("1s")) - 1
    mom = ret.rolling(pd.Timedelta("30s"), closed="right").mean()
    fwd = px.shift(freq=-pd.Timedelta("5s")) / px - 1
    return {
        "features": {"mom": mom},
        "labels": {"fwd": fwd},
    }
```

There is one function. It takes a pandas Series for each stream input, indexed by timestamp, and returns the features and the labels by name. The lags are gone. They were there to decide whether the program is allowed, and by the time any Python is written that has been decided. What is left reads like pandas a person might have written, which is the point: the output can be reviewed, and nothing about using it requires trusting the compiler at run time.

## How each operation is written

Each operation has to be written so that it reads no row later than the checker's rule assumed. Day 6 said this would constrain the generator, and here is where it does.

`shift(s, d)` is `s.shift(freq=d)`. With a `freq`, pandas moves the timestamps and leaves the values where they are, which is exactly the definition the lag rule was argued from: the row at time u becomes the row at u plus d. The tempting alternative, shifting by a number of rows, would be a different operation on any stream with a gap in it. `lead` is the same call with the sign turned.

`rolling(s, w, trailing, f)` is a time window in pandas with `closed="right"`. It covers the rows after t minus w, up to and including t. The default in pandas is the same, and it is written out anyway, because this is the argument the proof depends on and a default is easy to change by accident.

`rolling(s, w, centred, f)` adds `center=True`. What pandas does with that had to be found by experiment, since the lag rule depends on it. It covers the rows after t minus half of w, up to and including t plus half of w. So the latest row it reads is at t plus half the window, which is what the rule allowed for. On a bar grid it reads exactly as many bars ahead as the checker counted on day 7.

Arithmetic is pandas arithmetic. Two streams are lined up by timestamp, and where one side has no row the result is missing. Nothing is filled in from an earlier row. Carrying a value forward is what `asof` is for, and it should be asked for.

Six of the eight aggregations are pandas methods. `first` and `last` go through two small functions in the runtime module, because not every version of pandas has them for windows.

## Inputs are checked at the door

The compiler trusts two things it cannot see about an input: its declared lag and its declared grid. The lag cannot be checked from the data. The grid can. So the first lines of the generated function pass each input through `hto_rt.as_stream`, which requires a Series indexed by timestamps in strictly increasing order, and for an input declared on a bar grid, requires every timestamp to be a whole multiple of the bar width. An input declared `bar 1s` with a row at half past a second is refused with a message that says how many rows are off the grid and names the first.

Half of what day 7 called a promise the compiler cannot check is now checked, at run time, before any feature is computed.

## Names, numbers and durations

A name in the source keeps its name in Python unless Python or the generated code already uses that word, in which case it gets a trailing underscore: a stream called `class` becomes `class_`. A name that already ends in an underscore gets one more. That second rule looks odd and is what stops `class` and `class_` in the same program from colliding. The returned dictionaries always use the source names.

A whole number loses any leading zeros, which Python rejects.

Durations leave no trace. `let w = 30s` emits nothing, and every use of `w` has `pd.Timedelta("30s")` written in. This is the compile-time rule from day 5 paying off: a duration is always known, so it can always be a literal.

## How it was checked

There are three layers, and the third is the new one.

**The text.** Thirteen expect tests record the Python for small programs: bracket placement, each aggregation, both window modes, names, numbers, inputs of each kind, and the shape of the returned value. They also record that a program the checker rejects produces an error and no Python. That makes 134 expect tests in all.

**The values.** `scripts/eval_ref.py` is a second implementation of the language that contains no pandas at all. It runs a program on plain Python lists, one row at a time, straight from the definitions: a trailing window is a loop over the rows with a comparison in it. `scripts/diff_emit.py` generates random programs and random data, runs the generated Python and the reference on both, and requires every feature and label to have the same rows and the same values. So that more values are compared, every plain `let` of a stream is turned into a `label` first.

**The promise.** This is the test the project has been building towards. For each program a cut time T is chosen. A second data set is made that agrees with the first on every input row that was available by T, meaning its timestamp plus its declared lag is at or before T, and differs after that: values changed, rows removed, rows added. The generated Python runs on both. For an output with lag L, every row whose timestamp plus L is at or before T must be identical in the two runs, bit for bit.

That is the claim from day 6, turned into an experiment. The proof said a value at t depends only on input rows available by t plus L. The test changes everything that was not available and checks that nothing moved.

A test like that can pass for a bad reason: the data might be too sparse for a leak to show. So the script tests itself in the same run. An output with a lag above zero really does read ahead. For each one, the script also makes the comparison as if it were a feature, and counts how often the difference shows. If that count were ever zero, the detector would be blind and the script fails.

Each seed runs 355 programs: eleven hand-written ones on five data sets apiece, and 300 random ones. Per seed:

| | Seed 0 | Seed 1 | Seed 2 |
|---|---|---|---|
| Rows of values compared with the reference | 43,709 | 44,693 | 46,279 |
| Rows before the cut that stayed identical | 18,876 | 20,852 | 19,388 |
| Outputs that changed after the cut | 911 of 920 | 932 of 934 | 945 of 956 |
| Late outputs whose leak showed when treated as features | 116 of 247 | 117 of 274 | 129 of 276 |

Every program in those runs had all of its values compared. None was skipped for a division by zero.

The hand-written programs cover what the random ones would not think of: names that Python reserves, numbers with leading zeros, a duration passed along through several names, every aggregation in both window modes on both kinds of grid, and windows three nanoseconds long, where half a window is a nanosecond and a half. The script also checks the runtime module on its own, and that generated code refuses an input that is off its declared grid.

Twenty-six more bugs were planted, twenty in the generator and six in the runtime module, making 169. All were caught on the first run. The six in the runtime are caught only by the test of the generated code, since the expect tests are OCaml and cannot see Python. Two generator bugs were caught by the expect tests alone: a duration passed through a second name and then forgotten, and a bar input not checked against its grid. A hand-written program and a direct check were added to the script for those, and it now catches both.

One more experiment answers a question the table cannot: does the test of the promise do any work that the comparison of values does not already do? The value comparison was switched off and four of the planted bugs were tried again with only the leak test running.

| Planted bug | Reads the future? | Leak test alone |
|---|---|---|
| `shift` generated as `lead` | Yes | Fails, as it should |
| A trailing window generated as a centred one | Yes | Fails, as it should |
| `lead` generated as `shift` | No, it is only wrong | Passes |
| A window closed on both sides | No, it is only wrong | Passes |

So the leak test catches the bugs that are leaks and ignores the ones that are merely wrong. It needs no reference implementation to do it, only two runs of the same code.

## What this does and does not show

The generated code agreed with the reference on its first run, as the checker did on days 6 to 8. The same caution applies: I wrote both. The planted bugs are what measure whether the tests could have failed.

The non-interference test is an experiment and not a proof. It shows the promise holding on thousands of rows of random data. It cannot show it holding on all data.

It also takes the declared lags as given. The second data set is built from them, so a wrongly declared input is as invisible here as it is to the checker.

Everything was run on Python 3.13, pandas 3.0 and numpy 2.5. The generated code uses nothing recent on purpose, and it has not been run on any other version.

## Known limits

`bar`, `asof` and `zscore` are not generated yet, so `examples/pipeline.hto` does not compile to Python until day 11.

A shift far enough to leave the range of pandas timestamps, roughly the year 2262, fails when the code runs. The test skips programs that shift by centuries.

A constant divided by a constant zero is an error when the generated code runs, as it is in Python. A stream divided by zero gives infinity, as it does in pandas.

`first` and `last` in a window call a Python function for every row, which will be slow on a full day of ticks. Day 12 will show whether that matters.

Nothing here has been timed.

## Questions worth being able to answer

**Why does the generated code have no lags in it?**
A lag decides whether a program is allowed. Once it is allowed there is nothing left for the lag to do, so the output is ordinary pandas.

**Why `shift(freq=...)` and not a shift by rows?**
The lag rule was proved for moving every row's timestamp by a fixed time. A shift by rows moves each value to wherever the next row happens to be, which is a different distance at every gap.

**How do you test that generated code cannot see the future?**
Run it twice, on two data sets that agree on everything available by a cut time and differ afterwards. Every output row the type system says was known by the cut must be identical in both runs.

**How do you know that test would catch a leak?**
In the same run it treats outputs that really are late as if they were safe, and checks that the difference shows. It also has to catch the bugs planted in the generator.

**What can the generated code check that the compiler could not?**
That an input declared on a bar grid really is on that grid. The declared lag still has to be taken on trust.
