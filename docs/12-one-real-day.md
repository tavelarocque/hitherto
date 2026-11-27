# Milestone 12: one real day

This is the walkthrough for day 12 of the build plan. Until now every test ran on invented data. This milestone runs the compiled program on one real day of NASDAQ data and checks the result against two other implementations.

The plan for the day was short: export a symbol-day, write the pipeline by hand in pandas, and show the two agree. That part worked on the first try. The useful part was everything real data showed that invented data had not. There were four such things, and one of them changed the generated code.

## The data

The day is Apple on 30 December 2019, from NASDAQ's TotalView-ITCH feed. It does not come from the raw feed directly. itchbook already replays the full order book for each sample day and writes a tape: one fixed record for every execution message, carrying the best bid and ask as they stood just before that message. `scripts/export_itch.py` reads that tape and writes the two streams `pipeline.hto` declares.

`mid` is the mid-quote in dollars, half way between the bid and the ask, just before each execution message. `flow` is signed shares traded: positive when the buyer was the aggressor, negative when the seller was.

| | Records |
|---|---|
| Apple's records on the tape | 67,723 |
| Outside the regular session, dropped | 630 |
| Used for `mid` | 67,092 |
| Rows of `mid` written | 44,902 |
| Used for `flow` | 60,060 |
| Rows of `flow` written | 40,120 |

Two limits of this data are worth stating before anything else.

The mid-quote is known only at the moments something traded. The quote also moves between trades, and the tape does not record that. So this `mid` is a thinner stream than a real quote feed would give.

The export has rules for records it never met on this day. No Apple record was flagged as an orphan or over-executed, none fell under a halt, and none showed a locked or crossed quote. Those rules are written and have never run on a row.

The exported files go to `demo/data/`, which git ignores. Exchange data does not belong in a repository.

## What real data showed

### 1. Timestamps repeat

The 67,092 records sit on 44,902 distinct timestamps, to the nanosecond. One incoming order that fills five resting orders produces five messages with the same time.

A stream in this language has strictly increasing timestamps, and the runtime refuses anything else. That refusal is right: with two rows at one instant, "the latest row at or before t" has no single answer. But it means the export has to choose, and the choice is part of the data's meaning. For `mid` each timestamp keeps the last record in file order, which is the quote before the last fill of the sweep. For `flow` it keeps the sum of the signed shares, which is the whole incoming order.

Every test until today generated its own timestamps and never repeated one. The rule in the runtime was tested. That a real feed breaks it on about one record in three was not something invented data could show.

### 2. Half the seconds are empty

`pipeline.hto` builds one-second bars of the mid-price and takes returns between consecutive bars. On this day 11,000 of the 23,400 seconds in the session had no execution at all, which is 47 percent. Day 11 decided that an empty bar is missing, and listed that as questionable for a price. Here is what it costs:

| | Rows | With a value |
|---|---|---|
| One-second bars of `mid` | 23,400 | 12,400 |
| One-second returns | 23,401 | 7,274 |
| `fwd_ret`, the label | 23,405 | 7,068 |

A return needs two bars in a row to be present, so fewer than a third exist. The label exists on 30 percent of rows. The sixty-second volatility is built from a median of 17 returns where it should have 60. The program type checks, compiles and runs correctly, and what it computes is not what anyone would want.

The fix did not need a new feature. A count is zero for an empty bar where every other aggregation is missing, so a bar of counts has a row for every second. An `asof` against that reads, at each second, the latest mid-price at or before it:

```
let clock   = bar(mid, 1s, count)
let mid_1s  = asof(clock, mid)
```

A quiet second now keeps the last known price, and its return is zero. Both lines keep the lag at zero by rules that were already argued for on days 6 and 7, so nothing new has to be trusted. The result is `examples/pipeline_carry.hto`, the same program with those two lines in place of one.

| | `pipeline.hto` | `pipeline_carry.hto` |
|---|---|---|
| `momentum` rows with a value | 23,261 of 23,401 | 23,399 of 23,401 |
| `imbalance` rows with a value | 23,258 of 23,400 | 23,258 of 23,400 |
| `fwd_ret` rows with a value | 7,068 of 23,405 | 23,395 of 23,405 |

`pipeline.hto` is left exactly as it was, because it has been the acceptance target since day 1 and changing a target on the day it looks bad is a habit worth not starting. The carried version is the one to demo.

`imbalance` still has 142 missing rows in both. Those are ten-second stretches with no trade, where the honest answer is zero and the language says missing. There is no way to write "an empty sum is zero" yet.

### 3. A spread of zero that was not zero

The comparison with the reference interpreter failed on one row:

```
pipeline.hto: `momentum` DIFFERS from the reference at 2019-12-30 19:17:23+00:00
  compiled: 0.0   reference: nan
```

At that second the sixty-second window held two returns, and both were exactly zero. Two equal values have a standard deviation of zero, the mean was zero as well, and zero divided by zero is missing. That is what the reference said. The generated code said 0.0, because pandas returned a standard deviation of 5.25e-11 for that window.

pandas does not recompute each window. It keeps running sums and updates them as rows enter and leave, and what the departed rows leave behind is small but not nothing. Three measurements make the cause plain. Given only the two minutes before that second, pandas returned exactly zero. Given the last hour, it returned 1.34e-11. Given the last two hours, zero again. Given the whole day, 5.25e-11. The same window gave different answers depending on how much had come before it.

It also depends on the version. pandas 2.3.3 returns exactly zero in all six windows of this kind on the day. pandas 3.0.5 returns 5.25e-11 in all six. So the same program on the same data gave a number on one version and a missing value on the other.

This is not a look-ahead leak. Everything involved is in the past. It is a place where the generated code did not compute what the language defines, by an amount that looks negligible until something divides by it. Day 11 fixed the same thing for the full-sample z-score and wrote that pandas already made this exception for windows. That sentence was true of the version it had been tried on with the data it had been tried on, and it is corrected here.

The generated code now sends a rolling standard deviation through the runtime module:

```python
vol_60 = hto_rt.rolling_std(ret_1s.rolling(pd.Timedelta("1min"), closed="right"))
```

`rolling_std` asks pandas for the standard deviation, then sets it to exactly zero wherever the window's largest and smallest values are equal and it holds at least two. Everything else is left as pandas computed it.

While checking that, a probe found the mirror image in bars. The mean of a bar whose values are all the same should be that value, and a sum divided by a count lands one rounding step away in about one case in ten. The runtime now sets that exactly too. Real data did not show this one, a deliberate search did.

### 4. Six rows the hand-written version does not have

The compiled output has six rows that fall outside the grid a person would write: five rows of `fwd_ret` just before the first bar, all missing, and one row of `momentum` one second after the last bar, with a value.

They come from the definition of arithmetic on two streams, which gives a row for every timestamp either side has. `mid_1s / shift(mid_1s, 1s)` has a row at the last bar plus one second, because the shifted side does. The return there is missing. But a trailing window at that row still holds the returns of the seconds before it, and a mean ignores missing values, so `momentum` has a value there.

Nothing reads the future to make that row. It is a true statement about the last thirty seconds, stamped one second after the data ends. It is also not something a person would expect to find, and whether the language should trim such rows is a question for after v0. It is written down here so it is a decision and not a surprise.

## How it was checked

`scripts/diff_itch.py` checks both programs on the day in four ways.

**The export.** The two streams are derived from the tape a second time by a separate reader that uses only the standard library, and they must equal the exported files exactly, timestamp for timestamp and value for value. The exporter is also run again and must reproduce the files in `demo/data/`.

**By hand.** `scripts/pipeline_by_hand.py` is each program written in pandas by a different road. The generated code works in time: it resamples, shifts timestamps and uses windows measured in seconds. The hand-written version puts everything on a complete one-second grid and works in rows: shift by one row, a window of sixty rows. That is how this is usually written, and it is where off-by-one mistakes usually live.

**The reference.** The interpreter with no pandas in it is too slow for a whole day, so the day is cut into fifteen-minute slices that overlap by three minutes. Away from the edges of a slice, the interpreter's values are what the definitions give for the whole day, and the compiled output is compared with them there. The script checks that every output row fell inside at least one slice.

**The promise.** At twenty cut times the data after the cut is replaced: other values, and about a third of the later rows removed. The program is run again. Every feature row at or before the cut must be identical, and so must every label row at least five seconds before it. As on days 10 and 11, the label is also read as if it were a feature, and its leak must show.

| | `pipeline.hto` | `pipeline_carry.hto` |
|---|---|---|
| The export against a second reading of the tape | Equal, both streams | (the same data) |
| Rows compared with the hand-written version | 70,200 | 70,200 |
| Largest difference from it | 0 | 0 |
| Rows compared with the reference, in 33 slices | 80,988 | 80,988 |
| Output rows not covered by any slice | 0 | 0 |
| Rows known by the cut that stayed identical, over 20 cuts | 760,596 | 760,596 |
| Cuts at which later rows changed | 20 of 20 | 20 of 20 |
| Cuts at which the label, read as a feature, showed its leak | 15 of 20 | 19 of 20 |

The rows compared with the reference count a row twice where two slices overlap. The label read as a feature fails to show at some cuts for an ordinary reason: it only shows if a price in the five seconds after the cut changed, and in the original program most of those prices are missing in both runs.

The same run on pandas 2.3.3 gives the same table, number for number. The expect tests now number 140. The synthetic test from days 10 and 11 was run again after the change to the generated code and passes on seeds 0, 1 and 2 with 415 programs each, and on two larger batches, seeds 7 and 8 with 3,115 programs each.

The first run of the reference comparison failed for a reason that was mine and not the compiler's: a slice boundary cut a one-second bar in two, so the slice saw half a bar. Slices now begin and end on whole seconds. The second failure was finding 3.

Nineteen more bugs were planted, making 206. Five are in the generator and the runtime, around the new standard deviation and the bar mean. Fourteen are in the real-data scripts: ten in the exporter, such as a flipped sign on the flow, prices left in the feed's units and Eastern midnight taken for UTC, and four in the hand-written pipeline, to show that the comparison by hand is able to fail. One older bug was rewritten because the line it changed had moved. All 206 were caught in one run, which took 1,905 seconds in the sandbox on pandas 3.0.5.

Two kinds of bug cannot be run everywhere, and the script now says so in its output and does not count them as caught. The fourteen real-data bugs need the exported day and its tape. And the bug that hands a constant window's spread back to pandas changes nothing on a pandas that already returns zero there, so on such a machine there is nothing to catch. Both paths were tried. On pandas 2.3.3 that one bug is listed as skipped and the rest are caught, and with the tape hidden the real-data bugs are listed as skipped.

One more measurement puts the real day in proportion. Every planted bug in the generator and the runtime, 49 of them, was tried against the real-data check on its own, with the synthetic tests left out. It caught 21. The 28 it missed are nearly all about parts of the language these two programs never touch: z-scores, centred windows, `first` and `last`, forward joins, names that clash with Python. One miss is more interesting. Bars closed on the left pass on the real day, because no real timestamp falls exactly on a whole second and so the two kinds of bar hold the same rows. The invented data, which puts rows on whole seconds on purpose, catches that bug immediately.

So the real day is a narrow test that found three things the wide one had missed, and the wide test covers ground the real day never walks on. Neither replaces the other.

## What this does and does not show

The compiled program computes on a real day what two other implementations compute, and changing the future at twenty points in the day changed no row that the type checker said was already known.

That is one symbol on one day. Apple is one of the most heavily traded names on the exchange. A thinly traded one would have far more empty seconds and longer gaps, and has not been tried.

The agreement by hand is exact, with a largest difference of zero. That is less impressive than it sounds: both sides use pandas' own rolling sums on the same numbers, so they share any error pandas makes. Finding 3 is the proof. Before the fix, on pandas 3.0.5, the hand-written version agreed with the generated code on every row, and both were wrong in the same six places. Only the reference with no pandas in it disagreed.

A run of the whole day takes between 10 and 45 milliseconds in the sandbox, depending on the pandas version. That is one measurement on one machine and says nothing about larger data.

## Known limits

The mid-quote is sampled at executions only. Returns in a second with no trade are zero in the carried program even when the quote moved.

An empty sum is missing and cannot be made zero.

The output has rows past the edges of the data, as in finding 4.

A spread is exactly zero only when every value in the window is identical. Values that differ by rounding alone still give a tiny spread, and that limit from day 11 stands. The expanding z-score still relies on pandas for its zero. No failure was seen there on either version.

The declared lag of zero on both inputs is an assumption. The tape's timestamps are the exchange's. A system receiving the feed would see each row later by however long the network and its own handling take, and the compiler checks the lag that was declared, not the one that is true.

## Questions worth being able to answer

**Where does the real data come from, and what exactly is `mid`?**
From the tape itchbook writes after replaying the full order book for a NASDAQ sample day. `mid` is the mid-quote just before each execution message, so it is known only when something traded.

**Why did the export have to merge rows?**
One order filling several resting orders gives several messages with the same nanosecond timestamp. A stream needs strictly increasing timestamps, or "the latest row at or before t" has no single answer. The mid keeps the last record at each time and the flow keeps the sum.

**The original program gave a label on 30 percent of rows. Why?**
Forty-seven percent of one-second bars had no trade, an empty bar is missing, and the label needs two bars five seconds apart to both be present.

**How was that fixed without changing the language?**
A bar of counts has a row for every second, since a count is zero and not missing for an empty bar. An `asof` against that clock reads the latest price at or before each second. Both rules keep the lag at zero.

**Why did pandas return 5e-11 for the standard deviation of two zeros?**
It updates running sums as a window slides and does not recompute each window. What departed rows leave behind is tiny and not zero, and it grows with how much data came before. Version 2.3.3 guards against it and 3.0.5 did not on this data.

**Why did the hand-written version not catch it?**
It uses the same pandas routine on the same numbers, so it had the same error in the same six rows. Only an implementation that shares no code with pandas could disagree.

**Is real data a better test than invented data?**
It is a different test. It found three things invented data had missed. It also cannot tell a bar closed on the left from one closed on the right, because no real timestamp falls exactly on a whole second, and the invented data catches that at once.
