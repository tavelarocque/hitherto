# Milestone 14: fill

This is the walkthrough for day 14. Day 13 ended on a decision: the language could not say that a second with no trades has zero flow, and on an ordinary stock that left most of two features empty. You said to add the function. This milestone adds it, argues for its lag rule, and runs the result on the three real days.

It is the first addition to the language since day 8, and the first that real data asked for.

## What fill does

```
fill(s, x)
```

`s` is a stream and `x` is a number. The result has the same rows as `s`. Where `s` has a value, the result has that value. Where the value of `s` is missing, the result has `x`.

Three things it does not do are as much a part of the definition.

It adds no rows. A time at which `s` has no row has none in the result either. `fill` changes values and never the grid.

It does not carry anything forward. Every missing value becomes the same number. Keeping the last known price through a quiet second is a different operation, and day 12 already wrote it with a clock and an `asof`.

It leaves an infinite value alone. Infinite is a value. Only missing is missing.

The second argument has to be a number: a literal, a name bound to one, a `Num` input, or arithmetic on those. A stream there is an error. Filling one stream's gaps from another is a real operation, and its rule would be the one arithmetic already has, the later of the two lags. It was left out because nothing has asked for it yet, and each rule in this language is supposed to arrive with a reason.

## Why fill keeps the lag

The checker gives `fill(s, x)` the grid of `s`, the lag of `s` and the causes of `s`, all unchanged. Here is the argument, in the notation of day 6.

L_s is the declared lag of an input s. D(e, t) is the set of input rows behind the value of an expression e at time t. The claim that every rule must keep true is that each row (s, u) in D(e, t) satisfies

$$u + L_s \le t + L$$

where L is the lag the checker gives e.

Let e be a stream with lag L, and suppose the claim holds for e. By definition the result at t is one of two things:

$$\text{fill}(e, x)(t) = \begin{cases} x & \text{if the value of } e \text{ at } t \text{ is missing} \\ e(t) & \text{otherwise.} \end{cases}$$

Start with x. It is a number, and a number is a constant, known at every time. Day 6 used the same fact for a stream combined with a number. So no input row stands behind it:

$$D(x, t) = \varnothing.$$

Next, which of the two cases applies. That is decided by whether the value of e at t is missing. In the day 6 argument a missing value is a value like any other: an empty bar is missing because of the rows in its interval, a window is missing because of the rows inside it, a quotient is missing because of its two operands at t. Whatever makes e missing at t is among the rows that make e what it is at t. So the choice between the cases depends on rows in D(e, t) and on nothing else.

In the second case the result is e(t) itself, which depends on D(e, t) by definition.

Putting the three together, the rows behind the result are exactly the rows behind e:

$$D(\text{fill}(e, x),\ t) = D(e, t).$$

Take any row (s, u) in that set. The claim for e gives

$$u + L_s \le t + L.$$

That is the claim for `fill(e, x)` with the same lag L. So the lag is unchanged.

One thing the argument leans on should be said out loud. It treats "missing" as a value, decided by the same rows as any other value. It does not treat the existence of a row, and day 6 already listed that as outside the argument. `fill` adds no rows, so it adds nothing to that gap. It does change what the gap looks like in one place, which is under Known limits.

## The mistake this rule invites

There are two things a careless implementation could put where a value is missing, and they are not equally wrong.

The last value before the gap would be wrong and harmless: it computes a different function, from the past. The next value after the gap would be a look-ahead leak, and a quiet one, since in pandas it is one method name away, `bfill` in place of `fillna`.

Both were planted as bugs, and the comparison with the reference caught both at once. But the comparison of values is not the test this project exists to trust. So, as on days 10 and 11, the value comparison was switched off to see what the changed-future test does alone, on three seeds.

| Planted bug | Reads the future? | Changed-future test alone |
|---|---|---|
| `fill` reads the next value where one is missing | Yes | Failed on 1 seed of 3 |
| `fill` carries the last value forward | No, it is only wrong | Passed on all 3 |
| `fill` always fills with zero | No, it is only wrong | Passed on all 3 |

One seed in three is not good enough. The random test catches a backward fill only when a cut happens to fall inside a gap in the data, and with random data that is a matter of luck. So a case was built on purpose and added to `diff_emit.py`: trades in the first two seconds, nothing for five, then more, with everything after the fourth second changed. A `fill` that reached for the next value would carry a changed number back across the gap.

| Planted bug | Changed-future test alone, with the built case |
|---|---|
| `fill` reads the next value where one is missing | Fails on all 3 seeds, as it should |
| `fill` carries the last value forward | Passes on all 3 |
| `fill` always fills with zero | Passes on all 3 |

The lesson is the same one day 13 taught about cut times. A random test is only as sharp as the chance that it lands where the bug lives.

## The filled program on three real days

`examples/pipeline_fill.hto` is the carried program with `fill` in two places.

```
let flow_1s = fill(bar(flow, 1s, sum), 0)

feature momentum  = fill(rolling(ret_1s, 30s, trailing, mean) / vol_60, 0)
```

The first says a second with no trade has zero flow. That is a fact about the market. The second says a quotient with no value counts as zero momentum, which covers the quiet minute where zero is divided by zero. That is a choice, and a program is the right place for a choice to be visible.

| Feature rows with a value | Apple | CROX | TRNX |
|---|---|---|---|
| `momentum`, carried | 23,399 of 23,401 | 21,919 of 23,399 | 6,344 of 23,393 |
| `momentum`, filled | 23,401 of 23,401 | 23,399 of 23,399 | 23,393 of 23,393 |
| `imbalance`, carried | 23,258 of 23,400 | 8,830 of 23,275 | 1,620 of 23,380 |
| `imbalance`, filled | 23,400 of 23,400 | 23,275 of 23,275 | 23,380 of 23,380 |

Every feature row now has a value on all three days. The label is unchanged, as it should be: it was not touched.

A filled feature is not a better feature. On the median stock `momentum` is now zero on 84 percent of rows, where before it was missing on 73 percent of them. What changed is that the program says so and a model downstream receives a number. Whether zero is the right number is a question about markets that the compiler has no opinion on.

## How it was checked

The checker and its reference agree on 9,000 random programs, 3,000 for each of seeds 0, 1 and 2. The generator now writes `fill` into 1,038 of them, about one call in seven made wrong on purpose: no number, a duration or a stream where the number goes, a third argument.

The generated code agrees with the reference interpreter on 425 programs for each of the same seeds, 25 hand-written ones on five data sets each and 300 random. It agreed on its first run. As on day 6, that is weaker evidence than it sounds, because the generator's line and the interpreter's line were written the same day from the same sentence. The planted bugs are the stronger evidence.

On the three real days `diff_itch.py` now runs three programs. The filled one agrees with its hand-written version on every row with a largest difference of zero, agrees with the reference on every output row, and at twenty cut times per day no row known by the cut changed. The hand-written version takes a different road here too: it fills the empty seconds while building the grid, and replaces missing quotients with a mask, and never calls `fillna`. The same run on pandas 2.3.3 prints the same lines apart from timings.

Thirteen more bugs were planted, making 224: seven in the checker, four in the generator and two in the hand-written pipeline. The first trial of them was not clean. Two of my own mutations did not compile, each leaving a variable unused. Two more, a `fill` that accepts a stream where its number goes and one that accepts extra arguments, were caught by the expect tests alone, because the generator for the checker comparison wrote those two mistakes too rarely to hit them in a thousand programs. The mutations were repaired and the rate raised. In the clean run of all 224, which took 1,954 seconds in the sandbox, every one was caught, and each of the eleven in the compiler by at least two different checks.

The rest of the sweep, on a clean build: 147 expect tests pass, the lexer and parser agree with their references on the six example files and 9,000 random programs each, and the three leak programs print exactly the text in their `.expected` files. None of this has been run on the Mac.

## Known limits

`fill` takes a number only. Filling from another stream is not in the language.

A filled value and a real value are indistinguishable afterwards. A zero that means "nothing traded" and a zero that means "buys and sells cancelled" are the same zero. If the difference matters, keep the count beside it.

The end of a sample still shows through, and a little differently. A bar exists for every second up to the last row of its input and for none after. Day 11 called that an end-of-sample effect and not a leak, and the changed-future test holds the end of each input fixed for that reason. Those last bars used to hold a missing value where nothing traded. Filled, they hold a zero. The limit is the same one. It now ends in a number.

An aggregation still has no minimum count. Day 13's infinite values in the original program are untouched by this, and `fill` should not be used to paper over them.

## Questions worth being able to answer

**What does `fill(s, x)` do, exactly?**
It gives the rows of s with the number x wherever the value is missing. It adds no rows, carries nothing forward and leaves infinite values alone.

**Why does it not change the lag?**
The result at a time is either the value s had there or a constant. Which of the two is decided by whether s is missing there, and that is decided by the same input rows as the value of s. So the rows behind the result are exactly the rows behind s.

**Why not let it carry the last value forward?**
That is a different function with the same rule, and the language can already say it with a clock and an `asof`. One name for one operation.

**What is the dangerous way to get this wrong?**
Filling a gap with the next value. It is one method name away in pandas, it looks reasonable, and it reads the future.

**Did the leak test catch that?**
The random one caught it on one seed of three, because it needs a cut to land inside a gap. A case with a gap built in now catches it every time.

**Is a filled feature better?**
No. It is a feature whose author has said what a quiet market means. On the median stock momentum is now zero on 84 percent of rows, where it was missing on 73 percent.
