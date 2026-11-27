# Milestone 5: lags and the checker's skeleton

This is the walkthrough for day 5 of the build plan. The first four days turned text into a tree. From here on the project is about meaning. This milestone builds the arithmetic on lags and the frame of the type checker around it, with one real operation, `shift`, to prove the frame works from end to end.

## What the checker is for

The parser accepts any program that is grammatical. The checker asks a narrower question: for every stream in the program, how long after a row's timestamp is that row's value really known? That quantity is the lag. A lag of zero means the value is known at its own timestamp. A lag of five seconds means it only becomes known five seconds later. A negative lag means it was already known beforehand, which leaves slack.

The rule that makes the language worth having is one line: a `feature` must have a lag of zero or less. Everything else in the checker exists to compute the lag correctly so that this one comparison can be trusted.

## What a lag is

A lag is either a whole number of nanoseconds, positive or negative, or the special value `future`, which means no finite bound exists. `future` is what a full-sample statistic will produce on day 8: it depends on every later row, so no amount of shifting makes it safe.

A lag is an upper bound and not an exact figure. "Lag 5ms" means "known by timestamp plus five milliseconds at the latest". This matters for what counts as a safe mistake. Reporting a lag later than the truth can only cause a feature to be rejected that might have been fine. Reporting one earlier than the truth can let a leak through. So every rounding, clamping and approximation in the checker is made in the later direction.

## The arithmetic

There are three operations on lags, and the whole type system is built from them.

Comparison orders lags by how late they are, with `future` later than everything. Maximum combines two lags: a value computed from two inputs is known only once both are, so it takes the later lag. Addition and subtraction move a lag by a delay.

Addition and subtraction saturate instead of wrapping. A 64-bit integer that overflows wraps around to the other end of its range, so a lag slightly beyond the largest representable value would become a huge negative number, and a leak of 292 years would look like the safest feature in the program. Instead, a lag that passes the top of the range becomes `future`, and one that passes the bottom stays at the bottom. Both are later than the true value, so both are still correct upper bounds.

These operations have to obey certain laws for the checker to be right, and the laws are tested directly. Maximum must be commutative and associative, since a program must not get a different lag because its operands were written in another order. Adding a delay must preserve order and must distribute over maximum, which is what will let the checker handle `shift(a + b, d)` and `shift(a, d) + shift(b, d)` identically. Fourteen such laws are checked over every combination of eight sample lags and seven delays, including both ends of the range and `future`: 3,480 cases, none failing.

## The checker's frame

The checker walks the program once, top to bottom, carrying an environment: a table from each name defined so far to what is known about it. A name must be defined before it is used, and may be defined only once. Both rules fall out of the single pass with no extra machinery. `let a = a` is an error because `a` is not in the table yet when its own body is checked.

For each declaration it computes a type. An `input` has the type written beside it, taken on trust. A `let` has the type of its expression. A `feature` and a `label` must both be streams, and a feature must also pass the lag rule. A label is exempt because it is the thing being predicted, and a prediction target is supposed to come from the future.

Errors are reported one at a time, at the first problem in reading order. Inside a call, the arguments are checked left to right before the call itself is judged, so `shift(nope, also_nope)` complains about `nope`.

## Durations must be known at compile time

`shift(x, 5s)` lowers the lag by five seconds. For the checker to do that subtraction, it has to know the amount while it is checking, before any data exists. So the amount must be fixed in the program text. A literal qualifies. So does a name bound to one with `let w = 30s`, and the checker carries the value along with the name for exactly this purpose. An `input d : Duration` does not qualify, because its value arrives with the data.

This restriction is the same line Fonseca's paper draws. Its decidable fragment requires that availability never be computed from data values, and it proves that checking becomes undecidable once that is allowed. A shift by a run-time amount is exactly an availability that depends on a data value.

## Why shift lowers the lag

`shift(s, d)` is the stream whose value at time t is the value `s` had at time t minus d. The claim is that if `s` has lag L, then `shift(s, d)` has lag L minus d. The argument is short enough to write out in full.

Suppose `s` has lag L. By the meaning of a lag, for every timestamp u:

$$\text{the row } s(u) \text{ is known by time } u + L.$$

The shifted stream is defined by:

$$\text{shift}(s, d)(t) = s(t - d).$$

Apply the first line at the timestamp u = t minus d. The row being read is known by:

$$(t - d) + L.$$

Regroup the terms:

$$(t - d) + L = t + (L - d).$$

So the row of the shifted stream at time t is known by t plus (L minus d), which is the statement that its lag is L minus d.

The second step is the one to look at closely. It applies the lag at a different row from the one being produced. That is only valid if the lag holds uniformly for every row, which is the assumption made about every input: each row is known by its own timestamp plus the declared lag. Fonseca's paper assumes less, only that availability never decreases along a series, and under that weaker assumption the argument gives lag L and no reduction. The uniform bound is the price of being able to repair a late input by shifting it, and it is why the declared lag of an input has to be honest.

On an irregular stream there may be no row exactly at t minus d, and the shift reads the latest row at or before that time. Its timestamp is then even earlier, so the same bound holds.

## Annotations can only loosen

`let x : Stream[bar 1s, lag 5ms] = e` states a type and the checker verifies it. The kind and the grid must match. For the lag, the computed value must be at most the stated one, and from then on `x` carries the stated lag.

Stating a later lag than the truth is allowed, since it is a weaker claim. Stating an earlier one is an error, and it is the most important error in this milestone. If an annotation could lower a lag, any leak could be hidden by writing `lag 0ms` next to it. Fonseca's paper has the same rule for re-stamping a value and calls it the key rule for the same reason.

## What the skeleton does not do yet

Arithmetic and the functions `lead`, `rolling`, `bar`, `asof` and `zscore` are recognised and reported as not supported yet, with their own message so they are not confused with a misspelled name. The target program therefore stops at its fourth line, at `bar`. That message disappears over the next three days.

Error messages are single lines for now. The final form, with the cause and a hint underneath, is day 9.

## How it was checked

There are seventy-three expect tests, twenty-seven of them new: eight for the arithmetic, including the laws, and nineteen for the checker.

The reference checker is a third Python program, built on the reference parser and written directly from the rules. It uses Python's unbounded integers and clamps explicitly where the real checker saturates, so the two reach the same answer by different arithmetic. The random programs for this comparison are generated differently from before. The generator tracks which names are in scope and what kind each is, so about half the programs are accepted, and it makes deliberate mistakes at a low rate so every error message comes up. On 9,000 programs across three seeds the two checkers agreed on every type, every error message and every error position, across more than twenty kinds of error.

That agreement was not immediate, and the one disagreement is worth recording because the bug was in the reference. For a call written inside parentheses, such as `(zscore(x, 1s))`, the reference reported the error at the opening bracket, and the real checker reported it at the function's name, one column later. The real checker was right. The reference had used the start of the call's span, forgetting that day 4 widens a span to include brackets. A test for exactly this case was added.

Twenty-two new deliberate bugs were planted, making seventy, and all were caught. Three of them, in maximum, in the ordering of `future`, and in overflow on addition, were caught by the expect tests alone. No program can reach those functions yet, since the only operation is `shift`, which subtracts. The differential test will start to see them as the remaining operations arrive.

## Known limits

The checker trusts every declared lag. A wrong declaration on an input still compiles. A shift on a bar grid is not yet required to be a whole number of bars, which is day 7. `bar 0s` is still accepted as a type.

The build and all checks were run on OCaml 4.14.1, dune 3.14 and Menhir 20231231 in a Linux sandbox.

## Questions worth being able to answer

**What does a lag of 5ms mean, exactly?**
Every row of the stream is known no later than its timestamp plus five milliseconds. It is an upper bound, so the true delay may be smaller.

**Why does the arithmetic saturate?**
Wrapping would turn an enormous positive lag into a negative one and make a leak look safe. Saturating upward to `future` or holding at the bottom of the range keeps the result a true upper bound.

**Why must a shift amount be known at compile time?**
The checker subtracts it before any data exists. An amount that came from the data would make the lag depend on a data value, which is the case the paper proves cannot be checked in general.

**Why does shifting lower the lag, and what does that rely on?**
The shifted row at t is the original row at t minus d, known by t minus d plus L. It relies on the declared lag holding for every row, not only on availability being non-decreasing.

**Why can an annotation raise a lag but not lower it?**
Raising it weakens the claim, which is always safe. Lowering it would let a program relabel a value from the future as already known.
