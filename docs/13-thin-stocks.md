# Milestone 13: thin stocks

This is the walkthrough for day 13 of the build plan. The plan left this day as a buffer. It was spent on the question day 12 ended with: Apple is about the easiest stock there is to compute features on, so what happens on an ordinary one?

The compiler came through without a change. The generated code and the runtime are the same as on day 12, byte for byte. What did not come through was the target program, and behind it one thing the language cannot yet say. This document is mostly about that, and it ends in a decision that is yours to make.

## Choosing the stocks

Picking a thin stock by hand would let me pick one that makes a point, so the choice was made by a rule fixed before looking at any result.

Take the second sample day, 30 January 2020. Take every common stock listed on NASDAQ that had at least one execution against a displayed order in the regular session. That is 2,302 stocks. Sort them by the number of such executions. Take the one in the middle and the one nine tenths of the way up.

| | Apple | CROX | TRNX |
|---|---|---|---|
| Day | 30 Dec 2019 | 30 Jan 2020 | 30 Jan 2020 |
| Why this one | Day 12's choice | 90th percentile | The median stock |
| Executions used for `flow` | 60,060 | 3,344 | 385 |
| Rows of `mid` | 44,902 | 2,498 | 305 |
| One-second bars with no trade | 47.0% | 94.4% | 99.2% |
| Longest stretch with no trade | 19 seconds | 3 minutes | 22 minutes |

The middle row of that table is the one to hold on to. The median NASDAQ stock traded fewer than 400 times in six and a half hours. A pipeline built on one-second bars is describing a market that, for half of all stocks, is silent more than 99 seconds in every 100.

## What thin data showed

### 1. The original program produces almost nothing

`pipeline.hto` needs two consecutive one-second bars to both hold a trade before it has a return, and two bars five seconds apart before it has a label.

| Rows with a value, `pipeline.hto` | Apple | CROX | TRNX |
|---|---|---|---|
| `momentum` | 23,261 of 23,401 | 1,325 of 23,399 | 30 of 23,393 |
| `imbalance` | 23,258 of 23,400 | 8,830 of 23,275 | 1,620 of 23,380 |
| `fwd_ret`, the label | 7,068 of 23,405 | 109 of 23,403 | 2 of 23,397 |

On the median stock the label exists on two rows in the whole day. Day 12 called the original program questionable on real data. On a typical stock it is simply empty.

### 2. Carrying the price forward fixes the label and nothing else

`pipeline_carry.hto` keeps the last known price through a quiet second, and that is enough for the label.

| Rows with a value, `pipeline_carry.hto` | Apple | CROX | TRNX |
|---|---|---|---|
| `momentum` | 23,399 of 23,401 | 21,919 of 23,399 | 6,344 of 23,393 |
| `imbalance` | 23,258 of 23,400 | 8,830 of 23,275 | 1,620 of 23,380 |
| `fwd_ret`, the label | 23,395 of 23,405 | 23,393 of 23,403 | 23,387 of 23,397 |

The two features are another matter, and each fails for its own reason.

`imbalance` is missing on 62 percent of rows for CROX and 93 percent for TRNX. It is a ten-second sum of signed trade sizes. When nothing traded in ten seconds the true imbalance is zero. The language says missing, because day 11 decided that an empty bar is missing for every aggregation including a sum. For a price that decision was right. For a sum of trades it turns the most common state of the market, nothing happening, into no answer.

`momentum` is missing on 73 percent of rows for TRNX. With the price carried forward, a quiet minute has sixty returns of exactly zero. Their mean is zero, their spread is zero, and zero divided by zero is missing. That is the correct result of the division. Whether a quiet minute should count as zero momentum is a modelling choice, and the language gives no way to make it.

Neither can be worked around the way the price was. Day 12's fix worked because a count is zero for an empty bar. There is no arithmetic that turns a missing value into a number: missing plus anything is missing, and missing times zero is missing.

### 3. Two returns are not a spread

On CROX the original program gives `momentum` an infinite value on 28 rows and a value above 100 in size on 59 more, the largest being 5,546. On Apple the largest all day was 7.

These come from windows that hold exactly two returns. When a stock ticks up one cent and a little later one cent again, the two returns are nearly the same number. Their spread is tiny, a mean divided by it is enormous, and when they are exactly the same number the spread is zero and the quotient is infinite. The compiler is computing what was written. What was written takes a standard deviation of two points and divides by it.

The carried program has none of these on any of the three days, because sixty zeros dilute the two ticks. That is luck in how the program is written and not a protection. The language has no way to say "a spread needs at least ten values", and pandas has one for exactly this reason.

### 4. Where pandas runs out of digits

The comparison with the reference failed on one CROX row:

```
compiled: -5545.131370324859   reference: -5545.13138775912
```

They agree to eight digits and part at the ninth. The window is one of those in finding 3: two returns, -0.00025500 and -0.00025507, with a spread 5,000 times smaller than the values. Day 12 found that pandas' sliding sums leave a small error in a variance, between 1e-23 and 1e-21 on this data, whatever the variance is. Here the variance is itself only 2e-15, so that error is no longer far below it, and it shows in the ninth digit of the quotient.

This is the same thing as day 12's finding, met on a slope where day 12 met it at the bottom. When the spread is exactly zero the runtime now makes it exactly zero, because zero or not zero decides between a value and a missing value. When the spread is merely tiny, the result is a number with fewer correct digits than usual, and that is all.

I did not change the generated code for it. The alternative is to recompute every window from its own rows and not slide. That is exact, and for this step it took two thirds of a second on Apple's day against three milliseconds, measured once in the sandbox. Eight correct digits of a quantity that should not be trusted to one is not worth that. The comparison in `diff_itch.py` now carries an explicit allowance instead: for `momentum`, an error of up to 1e-19 in the variance it divides by, on top of the usual one part in a billion. For an ordinary window that allowance is smaller than the usual tolerance and changes nothing. Eleven rows on CROX needed it, and none on the other two days.

### 5. My own checks assumed Apple

Three parts of yesterday's check were written with dense data in mind, and thin data exposed each.

The slices for the reference comparison started their bars at the first row inside the slice, which is harmless when that row is a fraction of a second in and wrong when it is ten minutes in. They also knew nothing of the price before the slice, which the carried program needs. Each slice now gets a row at each of its two edges holding the last value known by then, taken from the data, and the comparison stays more than a window's reach away from the bars those rows sit in.

The cut times for the changed-future test were drawn at random. On a stock that trades every few minutes, a random cut almost never has a trade just after it, so the label read as a feature had nothing to show. Half the cuts now fall one nanosecond before a real row. That is also where a leak would be hardest to hide.

And the exporter has rules that real data hardly ever trips. Across the whole of 30 January 2020, about ten million records in the regular session, not one was flagged as an orphan or over-executed, not one had an empty side or a locked quote, 470 had a crossed quote and 40 fell outside normal trading. None of those were in the three stocks used. So `diff_itch.py` now begins by building a small invented tape that trips every rule on purpose, and checks the exporter against the second reader on that.

## How it was checked

`scripts/diff_itch.py` runs on every symbol-day in `demo/data/`. For each it checks the export against a second reading of the tape, then both programs against the hand-written version, against the reference interpreter slice by slice, and against a changed future at twenty cut times.

| | Apple | CROX | TRNX |
|---|---|---|---|
| Export against a second reading of the tape | Equal | Equal | Equal |
| Rows compared with the hand-written version, per program | 70,200 | 70,071 | 70,164 |
| Largest difference from it | 0 | 0 | 0 |
| Rows compared with the reference, per program | 81,150 | 81,021 | 81,114 |
| Of those, within the wider allowance only | 0 | 11 | 0 |
| Output rows not covered by any slice | 0 | 0 | 0 |
| Rows known by the cut that stayed identical, 20 cuts | 673,131 | 769,701 | 782,511 |
| Cuts where the label showed its leak, `pipeline.hto` | 16 of 20 | 1 of 20 | 0 of 20 |
| Cuts where the label showed its leak, `pipeline_carry.hto` | 18 of 20 | 9 of 20 | 10 of 20 |

The last two rows deserve a plain reading. In the original program on TRNX the label read as a feature never showed its leak, because that label has a value on two rows all day and there was nothing to show. The test proves less there, and the script says so in a comment and does not fail on it. For the carried program it must show at least once, and it shows at about half the cuts.

Apple's figures differ a little from day 12's because the cut times are now chosen differently. Nothing about Apple's outputs changed.

The same run on pandas 2.3.3 prints the same lines, apart from the timings.

Five more bugs were planted in the exporter, one for each rule the invented tape now trips, making 211: a crossed quote kept, a one-sided quote kept, records kept from outside normal trading, flagged records kept, and a record dropped for a flag that only says a size was capped. All 211 were caught in one run, which took 1,933 seconds in the sandbox on pandas 3.0.5.

The rest of the day was the sweep the plan asked for, on a clean build of the final code. The 140 expect tests pass. The lexer, the parser and the checker each agree with their references on the five example files and 9,000 random programs. The synthetic test of the generated code passes on seeds 0, 1 and 2 with 415 programs each. The three leak programs print exactly the text in their `.expected` files. None of this has been run on the Mac.

## A decision for you

The language needs one more function, and I have not added it because adding to the language is your call.

```
feature imbalance = fill(rolling(flow_1s, 10s, trailing, sum), 0)
```

`fill(s, x)` would give the stream `s` with every missing value replaced by the number `x`. Its lag rule is the simplest in the language: the lag does not change. The value at a row is either the value `s` had there or a constant, and whether `s` was missing there is known exactly when `s` is. In pandas it is `fillna`.

It would turn the 93 percent of `imbalance` that is missing on the median stock into the zeros they are, and it would let a program say that a quiet minute has zero momentum. It does not help finding 3. That needs a minimum count on an aggregation, which is a bigger change and can wait.

The cost is a rule in the checker and in its reference, a line in the generator, a case in the reference interpreter, tests and planted bugs for each. About one milestone of the size of day 7. It would push the README and demo to a fifteenth day. My recommendation is to do it: without it the demo on any stock but a giant shows a program whose features are mostly empty.

## What this does and does not show

On three symbol-days, from the most traded stock to the median one, the compiled programs compute what two other implementations compute, and changing the future changed no row the checker said was already known.

It shows nothing about whether these features are any good. Finding 3 is a reminder that a program can be free of look-ahead, compiled correctly, and still divide by a spread of two points. The compiler checks one property.

Three symbol-days from two sample days is still a small sample. All of it is from a tape of executions, so no stock here has been run on its full quote stream.

## Known limits

An empty sum is missing and cannot be made zero. This is now the main limit, not a footnote.

An aggregation has no minimum count. A spread of two values is a spread.

A spread far smaller than the values it is the spread of carries fewer correct digits, eight in the worst row seen.

The limits from day 12 stand: the mid-quote is sampled at executions only, the output has rows just past the edges of the data, and the declared lag of zero is an assumption about a feed that the compiler cannot check.

## Questions worth being able to answer

**How were the thin stocks chosen?**
By a rule fixed in advance: among the 2,302 NASDAQ-listed common stocks that traded against a displayed order that day, the one at the median of the count of such trades and the one at the 90th percentile.

**How thin is a typical stock?**
The median one traded fewer than 400 times in the session. 99.2 percent of its one-second bars held no trade, and its longest silence was 22 minutes.

**Why is `imbalance` missing on 93 percent of rows there?**
It is a sum of trades over ten seconds, an empty bar is missing even for a sum, and there is no function that turns a missing value into zero.

**Why could that not be fixed the way the price was?**
The price fix used the fact that a count is zero for an empty bar, which gave a clock to join against. No arithmetic turns missing into a number.

**Where did the infinite feature values come from?**
From windows holding exactly two returns that were the same number. Their spread is zero and a non-zero mean divided by it is infinite. The program asked for a standard deviation of two points.

**The compiled value and the reference differed in the ninth digit. Is that a bug?**
No. pandas slides its sums and leaves a small fixed error in a variance. That variance was 2e-15, so the error reached the ninth digit. Exactly zero is handled exactly. Merely tiny is less precise.

**What did you change in the compiler on day 13?**
Nothing. The changes are in the checks, which had been written with a heavily traded stock in mind.
