# Milestone 8: zscore and causes

This is the walkthrough for day 8 of the build plan. It has two parts. The first finishes the type rules: `zscore` was the last function without one, and with it all three leak programs are rejected. The second makes a rejection useful. Until now the checker could say a feature's lag was five seconds. Now it also says which operation put the five seconds there.

One piece was left out on purpose. `diff(s, d)` is not built, and `docs/exercise-diff.md` explains how to build it yourself.

## zscore

A z-score replaces each value with its distance from a mean, measured in standard deviations. The question for a pipeline is which mean. `zscore(s, expanding)` uses the mean and spread of the rows up to each row's own time. `zscore(s, full_sample)` uses the mean and spread of every row in the sample.

The second form is the leak. On a day of data, the first row of the morning is scaled using the afternoon. It is also the most natural thing to write, because the library call that standardises a column does exactly this.

The checker keeps the lag for `expanding` and gives `future` for `full_sample`. Both keep the grid. With that, `leak_zscore.hto` is rejected at line 11, column 13, the position written in its `.expected` file on day 1.

## Why expanding keeps the lag

The notation is the same as on day 6. L_s is the declared lag of input s, and D(e, t) is the set of input rows behind the value of e at t.

Let e have lag L. The expanding z-score at t is computed from the rows of e whose timestamp v satisfies:

$$v \le t.$$

So the input rows behind it are those behind e at each such v.

$$D(\text{zscore}(e, \text{expanding}),\ t) = \bigcup_{v \le t} D(e, v)$$

Take a row (s, u) from D(e, v) for one such v. The claim for e at v gives:

$$u + L_s \le v + L.$$

Since v is at most t:

$$v + L \le t + L.$$

Chaining:

$$u + L_s \le t + L.$$

This is the trailing window from day 6 with the start of the window pushed back to the beginning of the data. The start never mattered to the argument, only the end did.

## Why full sample is future

Suppose the sample runs from a first row at time a to a last row at time b. The full-sample mean is computed from every row, including the last.

Consider the z-score of the first row, at time a. For some lag L' to be correct, the last row of e would have to be known by a plus L'. That row is known by b plus L, so L' would need to satisfy:

$$b + L \le a + L'.$$

Rearranging:

$$L' \ge L + (b - a).$$

The right-hand side contains the length of the sample, b minus a. That is a fact about the data, and the checker works before any data exists. No lag written into the program is large enough for every sample, so the checker claims none and reports `future`.

As with a forward asof, no shift repairs this. A full-sample statistic can feed a label, and it can be used for analysis outside a pipeline. It can never feed a feature.

## Causes

A lag is a single number, and by the time a feature is rejected that number has passed through several operations. The message "its lag is +11s" is correct and does not say what to change. So each stream now carries, next to its lag, the list of steps that raised it. When a feature or an annotation is rejected, the list is printed under the message:

```
leak_bar.hto:12:16: error: feature `jump` reads the future: its lag is +1s, ...
  cause: bar(..., 1s, ..., at_start) at 11:15 adds +1s
```

That example is worth following, because the cause is not on the line with the error. Line 11 defines `mid_bar` with a start-stamped bar. Line 12 divides `mid_bar` by a shifted copy of itself. The cause was recorded on line 11, travelled through the name `mid_bar`, and survived the division because the unshifted side was the later one.

The rules for carrying causes are few.

A step is a cause when it moves a lag later: a `lead`, a centred window, a start-stamped bar. The line names the step, the position of the function's name, and how much it added. A step that adds nothing is not listed, so a `lead` by zero and a centred window of one bar leave no trace.

A declaration is a cause when it states a lag the program does not otherwise account for: an input declared with a lag above zero, or an annotation that states a later lag than the one computed.

A forward asof and a full-sample z-score are always causes, with their own wording, since what they add is not an amount.

A shift lowers the lag and leaves the causes alone. The list says what raised the lag, and a reader can see for themselves that the shift did not cover it.

Combining two streams keeps the causes of the later side, because that is the side whose lag the result has. When both sides are equally late, both lists are kept with repeats removed. Fixing one side alone would not lower the result, so the message should name both.

Once a lag is `future`, later finite steps are not added. Five more seconds on top of no bound explain nothing.

Causes are earliest first, in the order the data flows.

## What causes do not change

They change nothing about which programs are accepted. The lag is computed exactly as before, and the causes ride along beside it. Two things show this. Every expect test that existed before today still records the same first line, and where anything changed it was only that cause lines appeared underneath. And the type printed for every accepted program is unchanged.

They are also not a full account. The list has the steps that raised the lag and not the shifts that lowered it, so the amounts do not always add up to the lag in the message. In `shift(lead(x, 5s), 4s)` the lag is one second and the single cause says five. A complete ledger would be exact and much noisier, and the common case is one cause and one fix.

One property is worth stating because a message without it would be useless: a rejected feature always has at least one cause. A lag can only rise above zero through a late declaration or a raising step, and each of those is recorded when it happens. On 9,000 random programs, 785 features were rejected and every one of them named a cause.

The messages are still provisional. The `.expected` files have a header, the cause, and a hint line that suggests the fix. The cause text now matches. The header and the hints are day 9.

## How it was checked

There are 117 expect tests, twelve more than on day 7. The new ones cover both z-score modes, each kind of cause on its own, causes through names and through brackets, the order of several causes, what a shift leaves in place, which side of a combination is kept, and the equal case with a shared cause listed once.

The reference checker tracks causes too, written separately from the real one, and the two are compared on the whole error text. So a cause that is missing, repeated, out of order or at the wrong position is a disagreement. On 9,000 random programs across three seeds they agreed on every type and every message, including the cause lines under about 300 rejected programs per seed.

Twenty-three more bugs were planted, making 135. The first full run is worth describing exactly, because it was not clean. It caught 133. The other two were not missed bugs: they were mutations I had written badly, which did not compile after today's changes and so tested nothing. The script reports that case separately and counts it as a failure, which is what it is for. Both were rewritten, and a second full run caught all 135.

The first run also showed one gap. A bug that drops a stream's causes when a number is on the left of an operator, as in `2 * x`, was caught by the differential test alone, because every expect test had its number on the right. A test with the number on the left was added.

Four bugs are caught by the expect tests and not by the differential test. Three are new: keeping only the left causes when two sides are equally late, and a cause that points at the bracket around a call where it should point at the function's name, for `lead` and for a window. One is from day 6, a bar of zero width. The random programs seldom build those exact shapes. The expect tests cover them, and the generator could be taught to in a later milestone.

The planted-bug script now works on several copies of the repository at once, four by default. Each bug still gets a fresh build and all four checks. Only the waiting is shared out.

## Known limits

`diff` does not exist until you build it.

Error messages are one line plus cause lines. The header and hint lines of the `.expected` files are day 9.

Causes list what raised a lag and not what lowered it.

The build and all checks were run on OCaml 4.14.1, dune 3.14 and Menhir 20231231 in a Linux sandbox.

## Questions worth being able to answer

**Why is a full-sample z-score a leak when a rolling mean is not?**
A trailing mean at t uses rows up to t. A full-sample mean uses every row, so the first row of the day is scaled with information from the last.

**Why is its lag `future` and not some large number?**
The bound would have to be at least the length of the sample, which is a property of the data and unknown when the program is compiled.

**How does an error on line 12 know about a bar on line 11?**
Each stream carries the list of steps that raised its lag. The list is stored with the name when a `let` is checked and comes back when the name is used.

**When two streams are combined, whose causes are kept?**
Those of the later side, since the result has its lag. If the two are equally late, both, because fixing one would not help.

**Do causes affect which programs compile?**
No. The lag is computed the same way as before. Causes are carried beside it only to explain a rejection.
