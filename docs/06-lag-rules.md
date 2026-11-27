# Milestone 6: the lag rules

This is the walkthrough for day 6 of the build plan. Day 5 built the frame of the checker with one operation in it. This milestone fills the frame: arithmetic, `lead`, `rolling` and `bar` now have rules, the target program type checks from its first line to its last, and two of the three leak programs are rejected for the right reason at the right position.

It is also the milestone where the rules have to be argued and not only implemented. Most of them are not in Fonseca's paper, so the second half of this document is the argument that they are correct, written out one step at a time.

## A change to the plan

The plan put `bar` on day 7. That could not stand, because the day 6 target, `leak_window.hto`, calls `bar` on its fourth line and the checker would have stopped there. So `bar` moved forward a day, together with the rule that two streams in one sum must be on the same grid, which arithmetic needs from the start. Day 7 keeps `asof` and the remaining grid rules.

## What the checker now accepts

Arithmetic works on numbers and streams. A number is a constant, so it is known at every time and never changes a lag: `x * 2` has the lag of `x`. Two streams must be on the same grid, and the result takes the later of the two lags, because it is known only once both sides are.

`shift(s, d)` lowers the lag by `d` and `lead(s, d)` raises it by `d`. They are one function in the checker, called with subtraction or addition.

`rolling(s, w, trailing, f)` keeps the lag. `rolling(s, w, centred, f)` adds half of `w`, rounded up to a whole nanosecond.

`bar(s, d, f)` moves a stream onto a grid of one row every `d` and keeps the lag. `bar(s, d, f, at_start)` adds `d`. Writing `at_end` is allowed and is the same as writing nothing.

With these, `htoc --check examples/pipeline.hto` prints a type for all nine declarations. Both features come out at lag zero and the label at lag five seconds. `leak_window.hto` is rejected at line 11, column 18, with a lag of five seconds, and `leak_bar.hto` at line 12, column 16, with a lag of one second. Those are the positions and lags written in the `.expected` files on day 1. The text of the messages is still one line each and will take its final form on day 9.

## Choices made along the way

A duration is not a number. `5s * 2`, `1s + 1s` and `-5s` are all errors. Nothing in the target program needs them, and leaving them out keeps every known duration at zero or above, which removes a whole family of sign and overflow cases from the checker. Shifting by a negative amount is written `lead`.

Mode words are read by position. In `rolling(x, 10s, trailing, mean)` the third and fourth arguments are words, never names, so they are not looked up. A program may even define `let sum = ...` and still write `bar(x, 1s, sum)`. Outside those positions a mode word is an ordinary unknown name.

There is one spelling, `centred`. Writing `centered` gets an error that names the two valid modes.

Bars can be regrouped only into whole multiples. One-second bars can become five-second bars, and cannot become 1500-millisecond or 500-millisecond bars. A bar width, a window, and the width in a declared type must all be longer than zero. That last check closes a limit listed on day 5, and it had to be closed now: regrouping divides by the old width.

The aggregations are `sum`, `mean`, `std`, `min`, `max`, `first`, `last` and `count`. None of them affects a lag. The checker only confirms the word is one of the eight.

## What each operation means

An argument about correctness needs definitions to argue from, so here they are. A stream is a set of rows, and each row has a timestamp and a value.

`shift(s, d)` moves every row of `s` later by `d`. Its row at time t is the row `s` had at t minus d. `lead(s, d)` moves every row earlier by `d`. Its row at t is the row `s` has at t plus d.

A trailing window at t covers the rows of `s` from t minus w up to t. A centred window at t covers the rows from t minus half of w to t plus half of w.

A bar of width d stamped with its end time t covers the rows from t minus d up to t. The same bar stamped with its start time carries the timestamp t minus d instead. Put the other way round: a start-stamped bar with timestamp t covers the rows from t up to t plus d.

The arguments below use only the latest timestamp a window or bar can contain. They hold whichever end of the interval is treated as closed.

## What a lag promises

Each input stream s is declared with a lag, written L_s here. The declaration is a promise about the world: the row of s with timestamp u is available by the time u plus L_s at the latest. This is assumed for every row, and nothing in the compiler can check it.

For an expression e and a timestamp t, write D(e, t) for the set of input rows that the value of e at t is computed from. An element of D(e, t) is a pair (s, u): the row of input s with timestamp u.

The claim to prove is this. If the checker gives e a finite lag L, then for every timestamp t and every input row (s, u) in D(e, t):

$$u + L_s \le t + L.$$

In words: every input row behind the value of e at t was available by t plus L. A lag of `future` claims nothing, so there is nothing to prove for it.

The proof goes through the forms an expression can take. Each case assumes the claim for the smaller expressions inside and shows it for the larger one.

## The proof, case by case

**An input.** The value of an input s at t is its own row at t, and nothing else.

$$D(s, t) = \{(s, t)\}$$

The checker gives s its declared lag, so L equals L_s, and the claim for the one row in the set reads:

$$t + L_s \le t + L_s.$$

That is true.

**A number.** A number is computed from no input rows.

$$D(c, t) = \emptyset$$

The claim is about every row in an empty set, so it holds.

**Arithmetic on two streams.** Let e_1 have lag L_1 and e_2 have lag L_2, on the same grid. The value of their sum at t is computed from the value of each at t.

$$D(e_1 + e_2,\ t) = D(e_1, t) \cup D(e_2, t)$$

Take a row (s, u) from the first set. The claim for e_1 gives:

$$u + L_s \le t + L_1.$$

The maximum of two numbers is at least the first.

$$L_1 \le \max(L_1, L_2)$$

Chaining the two lines:

$$u + L_s \le t + \max(L_1, L_2).$$

A row from the second set goes the same way with L_2. The checker gives the sum the lag max(L_1, L_2), so the claim holds. Subtraction, multiplication and division read the same rows. A stream combined with a number adds no rows, and negation adds none, so both keep the lag.

**shift.** Let e have lag L. By the definition of shift:

$$\text{shift}(e, d)(t) = e(t - d).$$

So the rows behind the shifted value at t are the rows behind e at t minus d.

$$D(\text{shift}(e, d),\ t) = D(e,\ t - d)$$

Apply the claim for e at the timestamp t minus d. For every row (s, u) in that set:

$$u + L_s \le (t - d) + L.$$

Regroup the right-hand side.

$$(t - d) + L = t + (L - d)$$

The checker gives the shift the lag L minus d, so the claim holds.

**lead.** By the definition of lead:

$$\text{lead}(e, d)(t) = e(t + d).$$

So the rows behind the led value at t are the rows behind e at t plus d.

$$D(\text{lead}(e, d),\ t) = D(e,\ t + d)$$

Apply the claim for e at the timestamp t plus d.

$$u + L_s \le (t + d) + L$$

Regroup.

$$(t + d) + L = t + (L + d)$$

The checker gives the lead the lag L plus d, so the claim holds.

**A trailing window.** The window at t is computed from the rows of e whose timestamp v satisfies:

$$t - w < v \le t.$$

So the rows behind it are the rows behind e at each such v.

$$D(\text{rolling}(e, w, \text{trailing}),\ t) = \bigcup_{t - w < v \le t} D(e, v)$$

Take a row (s, u) from D(e, v) for one such v. The claim for e at v gives:

$$u + L_s \le v + L.$$

The window ends at t, so v is at most t.

$$v + L \le t + L$$

Chaining:

$$u + L_s \le t + L.$$

The checker keeps the lag L, so the claim holds.

**A centred window.** Now the timestamps in the window satisfy:

$$t - \tfrac{w}{2} \le v \le t + \tfrac{w}{2}.$$

Take a row (s, u) from D(e, v) for one such v. The claim for e at v gives, as before:

$$u + L_s \le v + L.$$

This time v can be as late as t plus half of w.

$$v + L \le t + \tfrac{w}{2} + L$$

Lags are whole nanoseconds, so the checker rounds the half up, which can only make the right-hand side larger.

$$\tfrac{w}{2} \le \left\lceil \tfrac{w}{2} \right\rceil$$

Chaining the three lines:

$$u + L_s \le t + \left(L + \left\lceil \tfrac{w}{2} \right\rceil\right).$$

The checker gives the window the lag L plus the rounded half, so the claim holds.

**A bar stamped with its end.** The bar with timestamp t is computed from the rows of e whose timestamp v satisfies:

$$t - d < v \le t.$$

This is the trailing window again with w replaced by d, so the same three lines give:

$$u + L_s \le t + L.$$

The checker keeps the lag L, so the claim holds.

**A bar stamped with its start.** The bar with timestamp t is computed from the rows of e whose timestamp v satisfies:

$$t < v \le t + d.$$

The claim for e at v gives:

$$u + L_s \le v + L.$$

The latest v is t plus d.

$$v + L \le t + d + L$$

Chaining and regrouping:

$$u + L_s \le t + (L + d).$$

The checker gives the bar the lag L plus d, so the claim holds.

**An annotation.** `let x : Stream[g, L'] = e` is accepted only when the lag L of e is at most the stated L'. The claim for e gives:

$$u + L_s \le t + L.$$

The check gives:

$$L \le L'.$$

Chaining:

$$u + L_s \le t + L'.$$

So the stated lag is also a true bound, and using it afterwards is safe.

**Saturation.** When a sum such as L plus d does not fit in 64 bits, the checker reports `future`, which claims nothing. When a difference falls below the range, it reports the bottom of the range, which is larger than the true value, so the inequality still holds with room to spare.

## What follows for a feature

A feature is accepted only when its lag L satisfies:

$$L \le 0.$$

The claim says every input row (s, u) behind the feature's value at t satisfies:

$$u + L_s \le t + L.$$

Chaining the two:

$$u + L_s \le t.$$

The left-hand side is the latest moment that row became available. So every input row a feature's value at t depends on was available at or before t. That is the statement the language exists to guarantee.

## What the argument rests on

Three things, and it is worth being exact about them.

The first is the declared lags. If an input is declared with lag zero and really arrives 200 milliseconds late, every conclusion above is false and the program still compiles.

The second is that the compiled program computes what the definitions say. This constrains the code generator on days 10 and 11. On an irregular event stream there may be no row exactly at t minus d. Moving every row's timestamp, as the definition does, is safe. Reading the latest row at or before the wanted time is also safe, because an earlier row only helps. Reading the nearest row, or the next row after, would break the shift and lead cases, since the row read could be later than the definition allows. The generated pandas will need tests that pin this down.

The third is that the checker implements the rules. That part is what the tests in this repository are for.

The argument is a proof on paper. It is not checked by a machine. It covers values and does not separately treat the existence of a row on an event grid, which is also information. It does not yet cover `asof` or `zscore`, which have no rules until days 7 and 8. Until all of that is done, the right description of the language is that its rules so far have a written argument, not that the language is proven sound.

Three cases above are Fonseca's rules: the maximum for arithmetic, the unchanged lag for a trailing window, and the check at a feature. The cases for shift, lead, centred windows and start-stamped bars are the additions. The shift case is the only one where the lag goes down, and it is the one that needs the declared lag to hold for every row and not merely on average.

## How it was checked

There are ninety-six expect tests, twenty-three more than on day 5. The new ones cover each rule with values worked out by hand, the argument checks for each function, the order in which problems are reported, the three leak programs, and the case from the scope document where shifting back five seconds makes a centred ten-second window safe.

The reference checker in Python was extended with the same rules, again using unbounded integers and explicit clamping. The random program generator was rewritten to track which grid every stream is on, so that it can write sums that are legal and bars that regroup cleanly, and still slip in the occasional mixed grid or 1500-millisecond bar. On 9,000 programs across three seeds the two checkers agreed on every type, message and position. About half the programs are accepted, and the rejected half spreads over thirty-nine kinds of error.

That agreement came on the first run, which deserves a caution. The reference was written by the same hand on the same day as the checker, so the two could share a misunderstanding of a rule. Agreement shows the rules were implemented the same way twice. The proof above is what says the rules are the right ones.

Twenty-nine more bugs were planted, making ninety-nine, and all were caught. One of them, a grid error that names the wrong operator, was caught by the differential test alone: the expect tests only ever mixed grids with `+` and `/`. Two cases with `-` and `*` were added, and the expect tests now catch it too. Four mutations from day 5 had to be re-aimed first, because the code they targeted was rewritten and the script refuses to count a mutation it cannot apply. Three bugs that only the expect tests could see on day 5, in the maximum, in the ordering of `future`, and in overflow on addition, are now caught by the differential test as well, since sums and `lead` reach that code.

## Known limits

`asof` and `zscore` are still reported as not supported, so `leak_zscore.hto` stops at its last line for the wrong reason.

A shift or a window on a bar grid is not yet required to be a whole number of bars. The lag is right either way, and the question is only what the operation means, which is day 7.

Error messages are single lines. The cause and hint lines in the `.expected` files are days 8 and 9.

The build and all checks were run on OCaml 4.14.1, dune 3.14 and Menhir 20231231 in a Linux sandbox.

## Questions worth being able to answer

**Why does adding two streams take the larger lag?**
The sum at t needs both values at t, so it is known only when the later of the two is known. The larger lag is an upper bound for both sides.

**Why does a centred window add half its length?**
The window reaches half its length past t, so its latest row is stamped t plus half the window and is known that much later. The half is rounded up because an upper bound may be too large and may never be too small.

**Why is a bar stamped with its start time a leak?**
The bar stamped t summarises the rows from t to t plus the width, so its value is not known until the bar closes. The stamp makes it look one bar earlier than it is.

**What exactly has been proved?**
That every input row behind an accepted feature's value at t was available at or before t, for programs built from arithmetic, shift, lead, rolling and bar. It assumes the declared input lags are true and the compiled code computes what the definitions say.

**Why can `lead(x, 5s) - lead(x, 5s)` not be a feature when it is always zero?**
The checker tracks which rows can reach a value, not what the arithmetic does with them. Both terms read a row five seconds ahead, so the lag is five seconds.

**Why is a duration not allowed in arithmetic?**
Nothing in v0 needs it. Without it every duration the checker handles is zero or positive, so there are fewer sign and overflow cases to get wrong.
