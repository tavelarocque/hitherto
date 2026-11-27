# Milestone 16: enough data

This is the first walkthrough after the fifteen-day plan. The language was finished as planned, and three things were left on its list of limits. You chose to start with the two small ones, and both come from the same place: day 13, where the thin stocks showed that a program can be free of look-ahead and still compute nonsense.

Two things are added. A window can now say how many values it needs before it gives an answer. And `fill` can now take a second stream in place of its number. There is still the same list of seven functions. Each addition is a new form of one that was already there.

## A window that waits

```
rolling(s, w, MODE, AGG, n)
```

The first four arguments mean what they always did. The fifth is a whole number, the minimum count. At each row the window is formed as before. If it holds at least n values, the result is the aggregation. If it holds fewer, the result is missing.

Four details are part of the definition.

It counts values, not rows. A row whose value is missing is in the window and does not count towards n. This is the same sense in which every aggregation already ignores missing values.

It holds for `count` too. Without a minimum, `count` of an empty window is zero. With one, a count below n is missing, like any other aggregation below n.

The number is written out in the program, from 1 to 999999999. A name bound to a number is refused, and so is `10.0`. The checker reads the digits as text and never computes with ordinary numbers, and this keeps it that way.

It is on windows only. A bar has no minimum count. Nothing has asked for one yet.

## Why a minimum count leaves the lag alone

The checker gives `rolling(s, w, MODE, AGG, n)` exactly the grid, lag and causes of the same call without n. The short version: the count looks at the rows in the window and at nothing else, so it cannot reach further than the window already did. Here is the argument in full, in the notation of day 6.

L_s is the declared lag of an input s. D(e, t) is the set of input rows behind the value of an expression e at time t. The claim every rule must keep true is that each row (s, u) in D(e, t) satisfies

$$u + L_s \le t + L$$

where L is the lag the checker gives e.

Let e be a stream, and write W(t) for the times of the rows of e inside the window at t. Day 6 defined the plain window as

$$r(t) = f\big(\{\, e(v) : v \in W(t) \,\}\big)$$

and showed that the rows behind it are the rows behind the values in the window:

$$D(r, t) = \bigcup_{v \in W(t)} D(e, v).$$

Day 6 also showed that every row in that union satisfies the claim with the lag L' that the rule gives, where L' is the lag of e for a trailing window and the lag of e plus the reach for a centred one:

$$u + L_s \le t + L'.$$

Now the new form. Let c(t) be the number of values in the window that are present:

$$c(t) = \#\{\, v \in W(t) : e(v) \text{ is not missing} \,\}.$$

The result with a minimum count is

$$r_n(t) = \begin{cases} r(t) & \text{if } c(t) \ge n \\ \text{missing} & \text{otherwise.} \end{cases}$$

The number n is a constant written in the program, so no input row stands behind it. The count c(t) is a function of the values e(v) for v in W(t), the same values r(t) is a function of. So which case applies is decided by rows in D(r, t), and the value in the first case is r(t) itself. Nothing new is read:

$$D(r_n, t) \subseteq D(r, t).$$

Take any row (s, u) in D(r_n, t). It is in D(r, t), so by day 6

$$u + L_s \le t + L'.$$

That is the claim for the new form with the same lag L'. A trailing window with a minimum count keeps the lag, and a centred one is late by the same reach as before.

## What pandas does with a count

pandas has this feature already, under the name `min_periods`, and for seven of the eight aggregations the generated code simply passes n through. The eighth was checked before any code was written, because a count is the one aggregation whose answer is about missing values.

Take eight one-second rows where three values are missing, a three-second trailing window, and a minimum of two.

| Row | 1 | 2 | 3 | 4 | 5 | 6 | 7 | 8 |
|---|---|---|---|---|---|---|---|---|
| Value | 1 | missing | missing | 4 | 5 | missing | 7 | 8 |
| Values in the window | 1 | 1 | 1 | 1 | 2 | 2 | 2 | 2 |
| `mean` in pandas, `min_periods=2` | missing | missing | missing | missing | 4.5 | 4.5 | 6 | 7.5 |
| `count` in pandas, `min_periods=2` | missing | 1 | 1 | 1 | 2 | 2 | 2 | 2 |
| `count` here, minimum 2 | missing | missing | missing | missing | 2 | 2 | 2 | 2 |

For a mean, pandas holds the window to two values. For a count, it holds the window to two rows, missing or not, and then reports how many values there were. So rows 2 to 4 answer 1 to a question that asked for at least 2. Both pandas versions here, 2.3.3 and 3.0.5, do the same.

That is defensible for pandas and wrong for this language, where the minimum has one meaning. So a count with a minimum goes through the runtime module: `rolling_count` takes the plain count and blanks it where it is below n. The standard deviation still goes through `rolling_std` as it has since day 12, now with the minimum passed along. Everything else is one more argument in the pandas call.

```
vol_fast = hto_rt.rolling_std(ret_1s.rolling(pd.Timedelta("1min"), closed="right", min_periods=10))
n = hto_rt.rolling_count(a.rolling(pd.Timedelta("10s"), closed="right"), 4)
```

The pandas behaviour was then planted as a bug, a count generated the plain pandas way, and it is caught.

## Fill from a second stream

```
fill(s, b)
```

`s` and `b` are streams on the same grid. The result has the rows of `s`. Where `s` has a value, the result has that value. Where the value of `s` is missing, the result has the value `b` has at the same timestamp. If `b` has no row there, or its value there is missing too, the result stays missing.

It adds no rows, as on day 14. A row that only `b` has is not in the result. It reads `b` at the same timestamp and nowhere else, so it carries nothing forward. The two must be on one grid for the same reason two sides of a sum must: on different grids "the same timestamp" would mostly not exist.

Day 14 left this out with the words "nothing has asked for it yet". The next section's example is what asked.

## Why this fill does change the lag

The short version: the result is sometimes a value of `s` and sometimes a value of `b`, so it is known only once both are. The lag is the later of the two, which is the rule a sum already has.

In full. Let e have lag L_e and b have lag L_b, and suppose the claim holds for each. The result at t is

$$\text{fill}(e, b)(t) = \begin{cases} e(t) & \text{if the value of } e \text{ at } t \text{ is present} \\ b(t) & \text{otherwise.} \end{cases}$$

Which case applies is decided by whether e is missing at t. Day 14 argued that this is decided by the rows behind e at t and by nothing else. In the first case the value depends on D(e, t). In the second it depends on D(b, t). So

$$D(\text{fill}(e, b),\ t) \subseteq D(e, t) \cup D(b, t).$$

Take a row (s, u) in that union. If it is in D(e, t), the claim for e gives

$$u + L_s \le t + L_e \le t + \max(L_e, L_b).$$

If it is in D(b, t), the claim for b gives

$$u + L_s \le t + L_b \le t + \max(L_e, L_b).$$

Either way the claim holds with lag max(L_e, L_b). The causes follow the rule a sum has too: those of the later side, and of both when they are equally late.

The rule is coarser than the truth in one way. At a row where e has a value, the result is known as early as e is, even if b is late. But a type gives a stream one lag for all its rows, and whether a given row is the filled kind is a fact about data. So the whole stream is as late as its latest possible row.

## The mistake this rule invites

Day 14 proved that `fill` keeps the lag of its stream. The obvious way to add a stream argument is to keep that rule. It would be a leak, and a clean one:

```
feature f = fill(x, lead(x, 5s))
```

Under the day 14 rule this is a stream with the lag of `x`, which is zero, and the feature passes. Every gap in `x` is then filled with the value from five seconds later.

That rule was planted as a bug. The independent reference for the checker catches it at once, since it was written from the definition and takes the later lag. As on days 10, 11 and 14, the more interesting question is what the changed-future test does on its own, because that is the test of the promise and not of the text.

| Planted bug | Random programs and random cuts only | With the fixed programs and the built case |
|---|---|---|
| A fill from a stream keeps the lag of its first stream | Passed on all 3 seeds | Fails on all 3, as it should |
| A minimum count makes a centred window available at once | Fails on all 3 | Fails on all 3 |

On random programs alone, the wrong fill rule was never seen on any of the three seeds. To see it, a random program has to fill from a later stream, the first stream has to be missing at a row near the cut, and the second has to change just after it. That did not happen in 900 programs. The wrong window rule needs only a centred window with a count near a cut, and that is common.

So a case was built on purpose and added to `diff_emit.py`. Two streams of one-second bars, the first with gaps. One output fills the first from the second read two seconds ahead, and two outputs fill safely. Everything after second four is changed. The late output is checked at the lag the compiler gives it: its rows up to second two must not move. With the correct rule the lag is two seconds and they do not. With the planted rule the compiler says zero, the rows at seconds three and four are held to the promise, and they move. The test also requires that those two rows do move when the output is read as a feature. If they did not, the case would prove nothing.

This is the third time the same thing has happened, after cut times on day 13 and gaps on day 14. A random test finds what it happens to land on, and each new rule needs one case that lands on it by construction.

## The program that waits for enough data

`examples/pipeline_enough.hto` is the first target program with its spread rewritten in three lines.

```
let vol_fast = rolling(ret_1s, 60s, trailing, std, 10)
let vol_slow = rolling(ret_1s, 10min, trailing, std, 10)
let vol      = fill(vol_fast, vol_slow)

feature momentum  = rolling(ret_1s, 30s, trailing, mean) / vol
```

A spread over one minute needs ten returns. Where a minute has fewer, the spread of the last ten minutes is used, under the same condition. Where neither has ten, the spread is missing and so is the feature.

Day 13 found the problem this answers. In the original program on CROX, `momentum` was infinite on 28 rows and above 100 in size on 59 more, every one from a spread taken over exactly two returns. Here is the same feature on the three real days, measured by compiling each variant and running it.

| `momentum` | Apple | CROX | TRNX |
|---|---|---|---|
| Original: rows with a value | 23,261 | 1,325 | 30 |
| Original: infinite | 0 | 28 | 0 |
| Original: above 100 in size | 0 | 59 | 0 |
| Original: largest finite size | 6.9 | 5,546 | 0.7 |
| Minimum of 10, no fallback: rows with a value | 18,763 | 3 | 0 |
| The example: rows with a value | 23,277 | 755 | 0 |
| The example: infinite, or above 100 in size | 0 | 0 | 0 |
| The example: largest size | 3.5 | 3.4 | no values |

Three things in that table are worth reading slowly.

The minimum on its own removes every bad value on CROX and nearly every good one with them: three rows are left. A stock at the ninetieth percentile of activity almost never has ten one-second returns inside a minute. That is what the fallback is for, and it brings back 752 rows.

On Apple the example has slightly more rows than the original, 23,277 against 23,261, and a largest value half the size. The minimum on its own would cost Apple 4,498 rows. The ten-minute spread supplies 4,514. It returns all but eight of the lost rows, the eight where neither window holds ten returns, and adds 24 the original never had: 18 where the minute held a single return, and 6 where it held two equal ones, which is zero divided by zero.

On TRNX the feature is gone entirely. The original gave it 30 values all day, and every one of them was a spread over fewer than five returns: a minimum of five already leaves none. The honest reading is that the median stock has no one-second momentum to measure with this program. The carried program of day 12 is the right starting point for it, and this example was written against the original on purpose, to show the problem and its repair in the place day 13 found it.

A longer fallback keeps more. With a thirty-minute spread in place of the ten-minute one, CROX has 2,798 rows with a value. The example stops at ten minutes because the reference interpreter has to look back as far as the longest window on every slice of every day, and thirty minutes made that check several times slower for no new information.

## How it was checked

The expect tests went from 147 to 158. The eleven new ones cover the types the two forms give, the errors for a bad minimum count, the order in which the arguments of `rolling` are judged, the lag and causes of a fill from a late stream, the generated Python for every aggregation with a minimum, and the new example checked and compiled.

The checker and its reference agree on 9,000 random programs, 3,000 for each of seeds 0, 1 and 2, with 1,396, 1,380 and 1,371 accepted. The generator now writes a fifth argument on a window in 1,395 of those programs and a fill whose second argument is not a plain number in 496. About one minimum count in three is wrong on purpose: zero, a decimal, a negative, a name, a duration, ten digits, two of them.

The generated code agrees with the reference interpreter on 475 programs for each seed: 35 hand-written ones on five data sets each, and 300 random. The ten new hand-written programs put every aggregation through a minimum count in both window modes and on both kinds of grid, and one program fills streams from each other in ten different lines. It agreed on its first run, which is weak evidence for the same reason as on days 6 and 14: the generator's line and the interpreter's were written on the same day from the same sentence. Two built cases sit beside the random ones: the table of eight rows above, where a count must be held to values and not rows, and the late fill.

On the three real days `diff_itch.py` now runs four programs. The new one agrees with its hand-written version on every row with a largest difference of zero, on all three days. It agrees with the reference on every output row: 80,808 rows on Apple, 80,679 on CROX and 80,772 on TRNX. At twenty cut times per day no row known by the cut changed. The hand-written version works in rows on a complete grid, 60 rows and 600 rows, and never mentions a time window. The script had assumed that no value reaches back more than a minute, which a ten-minute window breaks, so each program now states its own reach and the slices are sized from it.

Twenty more bugs were planted, making 248: eleven in the checker, four in the generator, two in the runtime module and three in the hand-written pipeline. Nine older bugs had to be pointed at new text, because the lines they change were rewritten today. One more was retired: "fill accepts a stream where its number goes" is no longer a bug. Its place is taken by a fill that accepts a duration.

The first trial of the new bugs was not clean, in the same two ways as day 14. One mutation of mine did not compile, leaving a variable unused. And one bug, a minimum count allowed to run to ten digits, was caught by the expect tests alone, because the generator wrote a ten-digit count too rarely to hit it in a thousand programs. The mutation was repaired and the rate raised. In the clean run of all 248, which took 2,207 seconds in the sandbox, every one was caught, and each of the fifteen in the compiler by at least two different checks.

The whole sweep was run from a clean build on pandas 3.0.5. The generated-code test on two seeds, the demo check and the real-data check were repeated on pandas 2.3.3 and print the same lines apart from timings. None of this has been run on the Mac.

## Known limits

A minimum count is a number of values. It says nothing about how they are spread. Ten returns in the last second of a minute satisfy a minimum of ten over that minute.

The minimum must be written out. `let n = 10` followed by a window that uses `n` is refused.

Bars and z-scores have no minimum count. An expanding z-score still starts from its second value.

A fill from a stream reads the same timestamp only. Filling from the most recent value of another stream is an `asof` followed by a fill, and has to be written that way.

A stream filled from a late one is late on every row, including the rows that were never filled.

On the median stock the new example has no momentum at all. A minimum count makes a thin feature honest. It does not make it exist.

## Questions worth being able to answer

**What does the fifth argument of `rolling` do?**
It is a minimum count. The window gives its aggregation only when it holds at least that many values that are present, and is missing otherwise. This holds for `count` as well.

**Why does it not change the lag?**
Whether the window has enough values is decided by the rows in the window. The plain window already depends on those rows and its lag already accounts for them. Nothing further is read.

**Where does pandas disagree?**
For a count. pandas holds a count to a minimum number of rows, missing or not, and every other aggregation to a minimum number of values. Here the minimum always means values, so a count with a minimum goes through the runtime module.

**What does `fill(s, b)` do, and what is its lag?**
It gives the rows of s, with the value of b at the same timestamp wherever s is missing. Its lag is the later of the two, because a row of the result can be a value of either.

**Why not keep day 14's rule, that fill leaves the lag alone?**
Because `fill(x, lead(x, 5s))` would then pass as a feature while reading five seconds ahead in every gap. The rule for a number held because a number is known at every time. A stream is not.

**Did the leak test catch that wrong rule?**
The random one did not, on any of three seeds. It needs a fill from a later stream, a gap near the cut and a change just after it, all at once. A case built to have all three catches it every time. The independent checker caught it immediately.

**What did the minimum count do on real data?**
On CROX it removed all 28 infinite values and all 59 above 100 in size. On its own it also removed nearly everything else, leaving 3 rows. With a ten-minute spread to fall back on, 755 rows have a value and the largest is 3.4.

**And on the median stock?**
Nothing is left. Its 30 values in the original were all spreads over fewer than five returns.
