# Milestone 7: asof and whole bars

This is the walkthrough for day 7 of the build plan. Day 6 gave the checker its lag rules. This milestone finishes the part of the language that deals with grids: `asof`, which joins two streams that are on different grids, and a rule that keeps a stream on a bar grid truly on that grid. After it, only `zscore` is left without a rule.

## asof

Arithmetic needs both streams on the same grid, so a tick stream and a one-second bar stream cannot be multiplied directly. `asof(a, b)` is the bridge. Its result has one row for every row of `a`, and the value in each row is the latest value of `b` at or before that time. Trade sizes and mid-prices are the usual pair: `asof(trades, mid)` gives the mid-price that was current at each trade.

The result is on the grid of `a`, since it has the rows of `a`. Its lag is the later of the two lags.

`asof(a, b, forward)` reads the next row of `b` at or after each row of `a` instead. Its lag is `future`. Writing `backward` is allowed and is the same as writing nothing.

The name clashes with Fonseca's paper, where `asof` reads a versioned store by availability time. The one here is a join on timestamps, in the sense of `merge_asof` in pandas. The rule itself is not new, though. The paper's rule for joining two values also takes the maximum.

## Why asof takes the later lag

The argument uses the same notation as day 6. L_s is the declared lag of input s, and D(e, t) is the set of input rows behind the value of e at t. The claim to keep true is that every (s, u) in D(e, t) satisfies u + L_s ≤ t + L.

Let a have lag L_a and b have lag L_b. For a row of a at time t, write v for the timestamp of the latest row of b at or before t.

$$v \le t$$

The value of the result at t is the value of b at v. Which rows the result has is decided by a. So the input rows behind the result at t are those behind b at v, together with those behind a at t.

$$D(\text{asof}(a, b),\ t) = D(b, v) \cup D(a, t)$$

Take a row (s, u) from the first set. The claim for b at v gives:

$$u + L_s \le v + L_b.$$

Since v is at most t:

$$v + L_b \le t + L_b.$$

And the maximum is at least L_b:

$$t + L_b \le t + \max(L_a, L_b).$$

Chaining the three lines:

$$u + L_s \le t + \max(L_a, L_b).$$

Now take a row (s, u) from the second set. The claim for a at t gives:

$$u + L_s \le t + L_a \le t + \max(L_a, L_b).$$

So the claim holds for the lag max(L_a, L_b).

One detail hides in the word "latest". Knowing that v is the latest row of b at or before t means knowing that b has no row between v and t. That is knowledge about b up to time t, which is available by t plus L_b, so it stays inside the same bound.

## Why a forward asof is future

The forward form reads the row of b at the first timestamp v with:

$$v \ge t.$$

Nothing limits how far after t that row is. A stream of trades can go quiet for a second or for an hour. For a lag L to be correct, the row read would have to be known by t plus L, and no single L can promise that for every gap.

So the checker reports `future`. That has a practical consequence worth knowing: no shift repairs it. `shift(asof(a, b, forward), 1min)` is still `future`, because subtracting from no bound leaves no bound. A forward asof can feed a label and can never feed a feature.

This is deliberately coarse. On a bar grid with no missing bars the next row would be at most one bar away, and a finer rule could say so. Bars do go missing, when nothing trades, and the type does not record whether they can. The coarse rule is the one that is always true.

## Whole bars

A stream on the grid `bar 1s` has rows at whole seconds. The type records the width and nothing else. Now consider `shift(x, 5ms)` on such a stream. Shifting moves every row five milliseconds later, so the rows land at five milliseconds past each second. The checker used to give the result the type `bar 1s` anyway, and that type was false. Adding the result to another one-second stream would then pass the same-grid check and pair rows that do not line up.

The rule that fixes this: on a bar grid, the amount in a `shift` or a `lead` must be a whole number of bars. A window in `rolling` follows the same rule, so that a window always means a whole number of rows. On an event stream there are no bars and any amount is allowed.

This changes what repairing a late input costs. One-second bars that arrive five milliseconds late have lag 5ms. Shifting by 5ms is no longer allowed, and shifting by one second gives lag -995ms. That is the true cost and not an artefact of the checker. A decision made on the one-second grid at time t cannot use the bar stamped t, which is not there yet. The newest bar it can use is the one stamped a second earlier. A program that wants the bar five milliseconds after it closes has to work on the event grid, where that timing can be expressed.

The rule also sharpens what a declared grid promises. Declaring an input as `bar 1s` now means its rows sit at whole multiples of one second from a common origin. Like a declared lag, this is a promise about the data that the compiler cannot check.

## Centred windows, counted in bars

Day 6 gave a centred window the lag L plus half the window, rounded up. On an event stream that stays. On a bar grid it was looser than it needed to be. A three-second centred window on one-second bars covers the rows at t minus one, t, and t plus one. It reaches one second ahead, and the old rule charged a second and a half. With shifts restricted to whole bars, that extra half would have cost a whole extra bar of staleness.

On a bar grid the rule is now the lag plus the whole bars that fit in half the window. The argument uses the fact the whole-bar rule protects: rows on a bar grid sit a whole number of bars apart.

Let e be on a grid of width g with lag L, and let the window be k bars.

$$w = k \cdot g$$

The window at t covers the rows of e whose timestamp v satisfies:

$$v \le t + \tfrac{w}{2}.$$

Both t and v are timestamps of rows on the same grid, so they differ by a whole number of bars. Write that number as m.

$$v - t = m \cdot g$$

Substitute both into the first inequality.

$$m \cdot g \le \tfrac{k \cdot g}{2}$$

Divide by g, which is positive.

$$m \le \tfrac{k}{2}$$

m is a whole number, so it is at most k over 2 rounded down.

$$m \le \left\lfloor \tfrac{k}{2} \right\rfloor$$

So the latest row in the window is at:

$$v \le t + \left\lfloor \tfrac{k}{2} \right\rfloor \cdot g.$$

The claim for e at v gives u + L_s ≤ v + L, and chaining:

$$u + L_s \le t + \left(L + \left\lfloor \tfrac{k}{2} \right\rfloor \cdot g\right).$$

The checker gives the window that lag. A window of one bar adds nothing, two or three bars add one bar, and ten bars add five. The centred-window leak in `leak_window.hto` is a ten-second window on one-second bars, so it is still rejected with a lag of five seconds.

For the code generator this sets a limit and not an exact shape. Whatever the emitted pandas does with an even number of bars, it may not read further ahead than half the window.

## Tests that had to change

Five expect tests from days 5 and 6 shifted or windowed a one-second bar stream by a few milliseconds. Under the new rule those programs are errors, so the tests were rewritten: the millisecond cases now use an event stream that arrives five milliseconds late, and the bar cases use whole seconds. Each changed expectation was worked out by hand before it was recorded. Changing expected output is the one edit that can hide a regression, which is why it is listed here.

## How it was checked

There are 105 expect tests, nine more than on day 6. The new ones cover both directions of `asof`, the join of two grids, the whole-bar rule for `shift`, `lead` and `rolling`, and centred windows of one, two, three, four and ten bars.

The reference checker was extended, and it computes the centred reach by a different formula from the real one: the real checker divides the window by the bar and halves the count, and the reference halves the window and then counts bars. The generator now writes `asof` calls, and on a bar grid it usually picks amounts that are whole bars. On 9,000 programs across three seeds the two checkers agreed on every type, message and position.

Thirteen more bugs were planted, making 112, and all were caught, each one by the expect tests and not only by a differential test. Three mutations from day 6 had to be re-aimed first, because the centred-window code they targeted was rewritten. The run takes about twenty minutes now, since every bug means a fresh build and four checks.

## Known limits

`zscore` is still reported as not supported, so `leak_zscore.hto` stops at its last line for the wrong reason. That is day 8.

A bar grid's origin is not in its type. Two inputs both declared `bar 1s` are assumed to share one, and nothing checks it.

The forward asof is `future` even where a finer bound would be true.

Error messages are single lines until day 9.

The build and all checks were run on OCaml 4.14.1, dune 3.14 and Menhir 20231231 in a Linux sandbox.

## Questions worth being able to answer

**What does `asof(a, b)` return, and why does it take the later lag?**
The rows of a, each holding the latest value of b at or before it. The value comes from b and the rows come from a, so the result is known only once both are.

**Why can a forward asof never be made safe by shifting?**
The next row of b can be arbitrarily far ahead, so no finite lag is true. A shift subtracts a fixed amount, and a fixed amount taken from no bound leaves no bound.

**Why must a shift on a bar grid be a whole number of bars?**
The type records only the bar width. A shift by part of a bar would move rows off the grid while the type still claimed the grid, and the same-grid check on arithmetic would then pass for rows that do not line up.

**What does it cost to use one-second bars that arrive five milliseconds late?**
One whole bar. At a grid time t the bar stamped t has not arrived, so the newest usable bar is the one stamped a second earlier.

**Why does a three-bar centred window add one bar and not one and a half?**
Rows on a bar grid are whole bars apart. The furthest row within a bar and a half of t is one bar ahead.
