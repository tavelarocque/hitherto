# Milestone 18: comparing stocks, and who counts

Milestone 17 added panels and universes and one honest sentence: nothing in it lets one stock's value depend on another's. This milestone ends that. It adds `across`, which compares stocks with one another at each bar, and three functions that build a universe from data: `present`, `top` and `ever`.

The new idea is small to state. A comparison between stocks reads two things, the values and the list of who is being compared. Each has a lag. The result is as late as the later one. A list built from the whole sample has no finite lag, so every feature that leans on it is refused.

Two things to know before reading on. Programs with a panel can still be checked and not compiled, as in milestone 17. And building this turned up a gap in what milestone 17 said about rows, which is written up below under "Rows that exist" and changes one definition for milestone 19.

## across

```
feature relative = across(ret_1s, listed, demean)
```

`across` takes a panel, a universe and a mode. At each bar it looks at the panel's values for the symbols that are members of the universe at that bar, and at nothing else. It never looks at another bar.

There are six modes. Three give every member a number of its own, so the result is a panel. Three give one number for the whole group, so the result is a stream.

| Mode | What it gives at each bar | Result |
|---|---|---|
| `rank` | each member's position among the members' values | panel |
| `demean` | each member's value less the members' mean | panel |
| `zscore` | that, divided by the members' standard deviation | panel |
| `mean` | the members' mean | stream |
| `sum` | the members' sum | stream |
| `count` | how many members have a value | stream |

The stream modes are how a market-wide number is made inside the program. The example builds an equal-weighted market return and takes it off each stock:

```
let market        = across(ret_1s, listed, mean)
feature vs_market = ret_1s - market
```

`market` is a stream. Set beside the panel `ret_1s` it is paired with every symbol, by the rule of milestone 17.

The panel and the universe must be on the same bar grid. A panel on the event grid has to go through `bar` first, since there is no shared moment on the event grid at which to compare anything.

The exact arithmetic of each mode is fixed in milestone 19, where the reference interpreter is written: how ties are ranked, the scale of a rank, what `zscore` gives a group of one. None of that bears on the lag, which is all this milestone decides.

## The lag of across

The rule: the result has the later of the panel's lag and the universe's lag.

Here is the argument, in the notation of milestone 17. An input row is (s, j, u): input s, symbol j, time u. L_s is the declared lag of input s. D(p, j, t) is the set of input rows behind the value of panel p for symbol j at time t. Write D(m, t) for the set of input rows behind the membership of universe m at time t, meaning the rows that decide which symbols are members then.

What the two arguments satisfy. The panel p has lag L_p, so for every symbol j, time t and row (s, k, u) in D(p, j, t),

$$u + L_s \le t + L_p.$$

The universe m has lag L_m, so for every time t and row (s, k, u) in D(m, t),

$$u + L_s \le t + L_m.$$

What `across` reads. Take a mode h that gives a panel, a symbol i and a time t. The value is computed from the membership of m at t and from the values of p at t for the members. So every row behind it is behind one of those:

$$D(\mathrm{across}(p, m, h), i, t) \;\subseteq\; D(m, t) \,\cup \bigcup_{j} D(p, j, t).$$

Take any row (s, k, u) in the left side. It is in one of the two parts on the right.

If it is in some D(p, j, t), the panel's claim gives

$$u + L_s \le t + L_p \le t + \max(L_p, L_m).$$

If it is in D(m, t), the universe's claim gives

$$u + L_s \le t + L_m \le t + \max(L_p, L_m).$$

Either way

$$u + L_s \le t + \max(L_p, L_m),$$

which is the claim for a panel with lag max(L_p, L_m).

For a mode that gives a stream there is no i, and the same containment holds for the one value at t. The same two cases give the same bound.

Neither lag can be dropped. A rank moves when a value moves, and it moves when a symbol joins or leaves the group. So the bound is the smallest one that is always true.

Compare this with the fact milestone 17 ended on. There, every row behind a symbol's result was a row of that same symbol. Here the union runs over every j. That is the whole difference between the two milestones, and it is why this one needed an argument of its own.

## Building a universe

An input universe states a list that comes from outside, with a lag someone vouches for. The three new functions build a list from a panel inside the program, and the checker works out the lag itself. All three need the panel to be on a bar grid.

```
let listed = present(mid_1s)
let busy   = top(trades, 100)
let traded = ever(mid_1s)
```

`present(p)` is, at each bar, the symbols for which p has a value at that bar.

`top(p, n)` is, at each bar, the n symbols with the largest values of p at that bar. The count n is a whole number written in the program, from 1 to 999999999, under the same rule as a minimum count on a window.

`ever(p)` is the symbols for which p has a value at any time in the sample. It is the same list at every bar.

### present and top

The rule: the universe has the lag of the panel.

Membership at time t is decided by looking at p at time t, for every symbol, and at nothing else. For `present` it is whether each symbol has a value. For `top` it is how the values compare. So

$$D(\mathrm{present}(p), t) \;\subseteq\; \bigcup_{j} D(p, j, t), \qquad D(\mathrm{top}(p, n), t) \;\subseteq\; \bigcup_{j} D(p, j, t).$$

Every row (s, k, u) on the right satisfies the panel's claim,

$$u + L_s \le t + L_p,$$

so every row on the left does, and that is the claim for a universe with lag L_p.

There is a condition hiding in the words "whether each symbol has a value". It is the subject of the next section but one.

### ever

The rule: the universe has lag `future`, meaning no finite lag is true of it.

Suppose some finite lag L were true. Then the membership of `ever(p)` at a time t would be decided by rows (s, k, u) with

$$u + L_s \le t + L.$$

Pick t early in the sample, and pick a symbol i whose rows all come later than every such u. Now compare two samples that agree on every row up to that point. In the first, symbol i has its later rows. In the second it has none. They agree on everything the bound allows, and they disagree on whether i is a member at t. So the membership at t is not decided by the rows the bound allows, and no finite L is true.

This is the same reasoning that gave `zscore(s, full_sample)` the lag `future` on day 8, applied to who is in the list in place of what a value is.

Shifting does not rescue it. `shift(ever(p), 60min)` is still `future`, since an hour off no bound is still no bound.

## Survivorship as a type error

`examples/leak_universe.hto`:

```
input mid : Panel[event, lag 0ms]

let mid_1min = bar(mid, 1min, last)
let ret      = mid_1min / shift(mid_1min, 1min) - 1
let traded   = ever(ret)

feature relative = across(ret, traded, demean)
```

Every line of it looks reasonable. Each stock's return is compared with the average return of the stocks that traded that day. The fault is in "that day": at ten in the morning nobody has the list of stocks that will have traded by four.

```
leak_universe.hto:16:20: error: feature reads the future
  feature `relative` has lag `future`, and a feature needs a lag of zero or less
  cause : ever(...) at 14:16 uses the whole sample
  hint  : use `present`, which lists the symbols that have a value at each bar
```

The feature is refused because of its universe and not its values, and the message says so. With `present(ret)` in place of `ever(ret)` the program is accepted. As a label, `across(ret, ever(ret), mean)` is accepted with lag `future`, since a label may look ahead.

The same happens with an input universe that is declared late, and with one made late by `lead`:

```
feature f = across(p, v, rank)          # v declared with lag 2s
  cause : input `v` at 6:7 is declared with lag +2s
  hint  : shift `v` back by 2s or more, in whole bars of 1s
```

When the panel and the universe are both late by the same amount, both causes are listed, since fixing one alone would not lower the lag. When one is later, only its causes are listed. That is the rule two series have followed since day 8.

## What this does and does not catch

It catches a universe that the program builds from the whole sample. It catches a universe input that is declared late and used in a feature without being shifted back.

It does not catch a file of survivors. If the data handed in as `mid` holds only the stocks that are still listed today, then `present(mid_1s)` is a list of survivors at every bar, its type says lag zero, and the checker accepts every feature built on it. The symbols of a panel still come from the data, and nothing here inspects the data.

It does not catch a false declaration either. `input liquid : Universe[bar 1min, lag 0ms]` is a claim that the list was known at the time. If the list was really made at the end of the year, the claim is false and the checker believes it, exactly as it believes a declared lag on a price feed.

So the accurate statement is narrow. Where a universe comes from is now written in the program, each way of making one has a lag, and the one way that uses hindsight cannot reach a feature. Survivorship that enters through the input files is outside the language.

On what is new: Fonseca's paper, which the lag rules here follow, has no operation across stocks, but its test set includes a survivorship-filtered universe that is accepted when clean and rejected when leaky. How it does that is not something this project has seen, so nothing in this milestone is claimed as new.

## Rows that exist

This is the part that was found and not planned.

`present(p)` asks whether a symbol has a value at a bar. The argument above treated that as something read off p at time t. Whether that is true depends on a question the earlier milestones left open on purpose: what decides whether a row exists at all.

Day 6 said its argument covers values and not the existence of rows, and for one stream that was a small gap. With a universe built from rows it is not small. Take

```
let trades = bar(flow, 1s, count)
let active = present(trades)
```

`count` gives an empty bar the value 0, which is a value. So a symbol is a member of `active` at every bar where it has a row at all, and the question is where `bar` gives a symbol rows.

Suppose each symbol's bars ran from its own first event to its own last event. That is the natural thing to build, and it is what the single-stream code does today. Then a stock that stops trading at 11:00 has no rows after 11:00, and a stock that trades until the close has rows all day. At 10:30 both are members. At 11:30 only the second is. But look at what membership at 10:30 says about the first stock: nothing. And about any stock at any bar: that it has a row here, which under this definition means it will have an event at or after this bar. Membership would carry "this stock trades again later", bar by bar, and the type would still say lag zero.

Now suppose instead that every symbol's bars ran over one shared range, from the panel's first event to its last. Then a stock that lists at noon has rows with count 0 all morning, and `present` calls it a member before it exists.

The definition that avoids both, and the decision for milestone 19: **in a panel, `bar` gives each symbol rows from the bar of its own first event to the bar of the panel's last event.** The start depends only on that symbol's past, since its first event has happened by then. The end is the same for every symbol, so having a row tells nothing about one stock that it does not tell about all of them. What is left is the one end-of-sample effect the single-stream docs already describe: the last bar of the day is the last bar because the data ends.

With that definition the condition the `present` and `top` arguments need can be stated. Call a panel p on a bar grid row-honest if, for every symbol i and time t, whether p has a row for i at t is decided by input rows (s, k, u) with

$$u + L_s \le t + L_p.$$

For `bar` of an event panel with lag L, stamped at the end of the bar, a row exists for symbol i at t exactly when i's first event is at some time u with u ≤ t. That event is a row behind the bar, and

$$u + L \le t + L,$$

so the bar panel is row-honest with the lag it already has. A bar stamped at its start reaches forward by its width d, the first event may be as late as t + d, and the lag of the result is already L + d for the same reason.

The other functions keep or combine the rows they are given: `shift` and `lead` move them, `rolling`, `zscore`, `fill` and `asof` keep the rows of their first argument, and arithmetic keeps the bars either side has. Each of these was gone through by hand in the same way. It is not presented here as proved, for a plain reason: the definition of a panel's rows is not built yet. Milestone 19 writes it down in the reference interpreter, redoes this argument against what is written, and tests it with a stock that appears partway through the sample and a stock that disappears partway through, each under a changed future.

An input panel that is already on a bar grid gets its rows from the file. For those the declared lag has to be read as covering rows as well as values. That is a claim about the data, like the lag itself, and the export in milestone 20 has to honour it.

Milestone 17 said a function on a panel is applied to each symbol by itself. That stays true of values. For which rows exist, `bar` on a panel now looks at one fact about the whole panel, its last event.

*Note added at milestone 19: running the bars to the panel's own last event was not enough, since where a panel's rows stop is also the future. They run to a moment worked out from the end of the whole sample. `docs/19-panels-that-run.md` has the case and the argument this section promised.*

## What is refused

| Program text | Message |
|---|---|
| `across(x, u, rank)`, x a stream | the first argument of `across` must be a panel, but this is a stream |
| `across(p, p, rank)` | the second argument of `across` must be a universe, but this is a panel |
| `across(e, u, rank)`, e on the event grid | the panel and the universe in `across` are on different grids, `event` and `bar 1s`: bring the panel to the universe's grid with `bar` first |
| `across(p, u, median)` | `median` is not an across mode: use `rank`, `demean`, `zscore`, `mean`, `sum` or `count` |
| `across(p, u)` | `across` takes 3 arguments (a panel, a universe and an across mode), but got 2 |
| `present(x)`, x a stream | the first argument of `present` must be a panel, but this is a stream |
| `present(e)`, e on the event grid | `present` needs a panel on a bar grid, and this one is on the event grid: use `bar` first |
| `top(p, 0)`, `top(p, 1.5)`, `top(p, k)` | the second argument of `top` must be a count of symbols: a whole number from 1 to 999999999, such as `100` |
| `present(p) + 1` | a universe cannot be used in arithmetic |
| `feature f = top(p, 5)` | a feature must be a stream or a panel, but this is a universe |
| `let a : Universe[bar 1s, lag 0ms] = ever(p)` | an annotation cannot lower a lag, with `ever` as the cause |

When two arguments are wrong the first one written is reported, and the grids are compared before the mode is read. Both orders are pinned by tests, since the Python reference has to produce the same message.

## The example

`examples/many_stocks.hto` gained a second half.

```
let listed = present(mid_1s)
let trades = rolling(bar(flow, 1s, count), 30min, trailing, sum)
let busy   = top(trades, 100)

let market = across(ret_1s, listed, mean)

feature relative  = across(ret_1s, listed, demean)
feature vs_market = ret_1s - market
feature strength  = across(imbalance, busy, rank)
```

`listed` is every stock that has a price at that second. `busy` is the hundred with the most trades in the last half hour. Both come out as `Universe[bar 1s, lag 0s]`, `market` as `Stream[bar 1s, lag 0s]`, and the three features as `Panel[bar 1s, lag 0s]`. `trades` is the case from the section above, a count over bars, so what `busy` means on real data depends on the row definition milestone 19 builds.

## How it was checked

The expect tests went from 173 to 181. The eight new ones cover the types of `across` in each mode and with each side late, the types the three builders give, ten features refused with their causes, thirteen misuses of `across`, seventeen misuses of the builders, a built universe used where a series belongs, the order in which two wrong arguments are reported, and the new leak program against its expected text.

The lexer, parser and checker each agree with their Python reference on nine example files and 9,000 random programs, 3,000 for each of seeds 0, 1 and 2. The checker accepted 1,163, 1,210 and 1,175 and rejected the rest across 68 kinds of error, up from 56 to 58. Of the 9,000 programs, 1,801 call `across`, 1,215 `present`, 526 `top` and 706 `ever`. Of the 3,548 accepted, 337 use one of the four and 78 have an `across` inside a feature or label. In 262 programs a feature is refused with `ever` listed as a cause.

The generated-code test still turns panels off and still draws the programs it drew on day 16: 142,095, 140,692 and 155,815 value rows on the three seeds, the same numbers.

Thirty-seven bugs were planted for this milestone, all in the checker, making 309. They include the ones that matter most: `across` forgetting the lag of its universe, `across` forgetting the lag of its panel, `ever` given the lag of its panel, and `ever` quietly treated as `present`.

The first trial found three things wrong with the checks and none with the checker.

One bug did not compile. Repaired, it turned out to change nothing: it moved the position in the `ever` cause from the function's name to the whole call, and a call starts at its function's name. It was replaced with one that points at the argument.

One bug was missed outright. It read the universe argument before the panel argument, which only shows when both are wrong, and no test or random program had two wrong arguments in one call. There is now an expect test for it and the generator writes such calls.

Ten were caught by the expect tests alone, the same weakness as in milestone 17. The generator was writing too few late panels inside `across`, too few bad counts for `top`, and almost never a universe built from an event panel. After those were raised, all 37 are caught by the comparison with the reference as well as by the expect tests.

In the full run of all 309, every one was caught. The run took 3,551 seconds in the sandbox, and that number needs a note. About eighteen minutes of it was one real-data check that hung as it started, using no processor time, on a bug in the export script that has nothing to do with this milestone. The check was stopped by hand. The runner counts a stopped check as a failed one, so that result was worthless, and the bug was run again by itself: the check passes on an untouched copy in thirty seconds and fails on the bugged copy in half a second, naming the rule the bug breaks. The cause of the hang was not found. The runner has no time limit on a check, which is a gap.

The real-data check, the demo check and the generated-code test were rerun on both pandas versions and print what they printed on day 16, apart from timings. None of this has been run on the Mac.

## Known limits

A program with a panel still cannot be compiled, so nothing in this milestone has been run on data. Every statement here about what `across`, `present`, `top` and `ever` compute is a definition. Milestone 19 builds them.

The lag rules for `present` and `top` rest on the row definition in "Rows that exist", which is decided and not yet built or tested.

A file of survivors, and a universe input with a false declared lag, both pass.

`across` compares within one bar. A ranking over the last hour has to be built as a rolling value first and ranked after.

There is no way yet to restrict a panel to a universe without comparing, and no universe arithmetic such as members of one list and not another.

The exact arithmetic of the six modes is not fixed.

The messages for a wrong number of arguments to the older functions still describe the first argument as "a stream".

## Questions worth being able to answer

**What does `across` do?**
At each bar it compares the panel's values for the symbols the universe lists at that bar. `rank`, `demean` and `zscore` give each member a number. `mean`, `sum` and `count` give one number for the group.

**What is its lag, and why?**
The later of the panel's lag and the universe's lag. The result is computed from the values at that bar and from who is in the group at that bar. Every row behind either one is within its own lag, so every row behind the result is within the later of the two.

**Why does the universe's lag matter if the values are on time?**
A rank or a group mean changes when the group changes. If the list of members is only known later, then so is the rank, however prompt the prices were.

**What is the difference between `present` and `ever`?**
`present` lists the symbols with a value at that bar, which is known at that bar. `ever` lists the symbols with a value at any time in the sample, which is not known until the sample ends. The first has the panel's lag. The second has no finite lag.

**Why can no finite lag be given to `ever`?**
Take two samples that agree up to any point and differ only in whether one stock trades after it. They give different lists at an early bar. So the list at that bar is not decided by any bounded stretch of data.

**Does the language catch survivorship bias now?**
It catches the kind written in the program: a universe built with `ever`, or a late universe used unshifted. It does not catch the kind that arrives in the files, where the data holds only stocks that survived.

**What was the gap about rows?**
`present` depends on whether a row exists, and the earlier proofs only covered values. If each stock's bars stopped at its own last trade, having a row would mean "trades again later". The fix is that in a panel every stock's bars run to the panel's shared last bar, starting from that stock's own first event.

**Has any of this been run on data?**
No. This milestone is types. The generated code, the reference interpreter and the tests on a changed future are milestone 19, and real data on about 200 stocks is milestone 20.
