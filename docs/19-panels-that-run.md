# Milestone 19: many stocks that run

Milestones 17 and 18 gave panels and universes types. This one makes them run. A program with a panel now compiles to pandas, a reference interpreter computes the same thing from the definitions, and the changed-future test of day 10 has been taught to make stocks appear, vanish and come back.

The lag rules did not change. No program that type checked before is refused now, and none that was refused is accepted.

What changed is everything the rules had left to this milestone: what the functions compute, and above all which rows a result has. Four definitions that looked natural turned out to leak the future through the existence of rows, and a fifth was found by the test after the first four were fixed. One of the four was a definition milestone 17 had written down, and one was the fix milestone 18 had proposed. This walkthrough is mostly about those, because they are the result.

## One rule about rows

Everything below follows from one sentence.

**Which rows a result has is decided by which rows its inputs have, by the moment the sample ends, and by nothing else. For one symbol, there is never a row from before that symbol's own first row.**

Values may depend on anything the lag allows. Rows may not depend on values, on who is a member of a universe, on where one symbol's data stops, or on where one panel's data stops.

The reason is `present`. It builds a universe from which symbols have a value at each bar, and its lag rule says that list is known as soon as the panel is. That is only true if having a row at a bar is itself something known by then. A row that exists because of something later is a leak that no lag rule sees, since the lag rules are about values.

A second sentence goes with it: **a symbol with no rows and a symbol that is not there are the same thing.** Nothing can tell them apart. A stock that first trades at noon is, at ten, a stock with no rows yet.

## Four definitions that leaked

### Bars that stop where the stock stops

For one stream, `bar` lays out a row for every bar from the first row to the last. Run for each symbol of a panel, that gives each stock bars up to its own last trade.

Then a stock that stops trading at 11:00 has no bar at 11:30, and one that trades until the close has. With `count`, an empty bar has the value 0, which is a value. So `present(bar(p, 1s, count))` at 10:30 lists exactly the stocks that will trade again at or after 10:30. Milestone 18 found this by reasoning and wrote it up.

### Bars that stop where the panel stops

Milestone 18's answer was to run every symbol's bars to the last row of the whole panel. That is what was first built here, and it is not enough.

A panel made inside the program does not end at a fixed moment. Take `asof(clock, p)` with a stream `clock`: its rows for a stock are the clock's rows from that stock's first row on. If the clock stops before any stock has started, the result has no rows at all, and whether that happens depends on when the first stock appears. Add a second panel and put the sum into bars, and the bars run to a moment that depends on the future.

That case is rare. The general fact is not: where a panel's rows stop is the panel's own future, in the same way as where one stock's rows stop.

So the bars of a panel run to a moment that no row of the panel can affect. It is called the reach of the panel, and the compiler works it out from the program and one fact about the data.

That fact is the end of the sample: the latest timestamp of any row of any stream or panel handed to the program. It is one moment for the whole run.

| Expression | How far its rows can reach |
|---|---|
| an input | the end of the sample |
| `shift(s, d)`, `lead(s, d)` | the reach of s, plus d or minus d |
| `bar(s, d, f)` | the stamp of the bar that holds the reach of s |
| `a + b`, and the other arithmetic | the later of the two |
| `asof(a, b)`, `fill(a, b)` | the reach of a, whose rows the result has |
| `across(p, u, MODE)` | the reach of p |
| anything else of one series | the reach of that series |

In the generated code it looks like this:

```
def run(mid, flow, index):
    end_ = hto_rt.end_of_sample(mid, flow, index)
    ...
    clock = hto_rt.bar_panel(mid, pd.Timedelta("1s"), "count", until=end_)
    ...
    b = hto_rt.bar_panel(hto_rt.each(p, lambda s_: s_.shift(freq=pd.Timedelta("2s"))),
                         pd.Timedelta("5s"), "sum", until=hto_rt.later(end_, pd.Timedelta("2s")))
```

`bar_panel` refuses to run if it finds a row later than `until`, with a message that says the fault is the compiler's. In the test that turns a wrong reach rule into an error at once.

A consequence worth knowing: if the prices in a panel stop at 15:00 and another input runs to 16:00, the panel's bars run to 16:00, empty for the last hour.

### A stream handed to every stock

Milestone 17 said a stream beside a panel is paired with every symbol. `fill(clock, p)` then gives every stock the clock's rows, all of them, including the ones from before the stock existed. A stock that first trades at noon gets a full morning of rows, with real values in them, because it turns up later.

So a stream beside a panel is first cut to start at the symbol's first row, and then the two are combined as two streams. This holds for arithmetic, `asof` and `fill`, whichever side the panel is on.

*Note added at milestone 20: that last sentence was too broad, and real data showed it. Where the panel stands first in `asof` or `fill`, the panel gives every row and the stream is only read, so there is nothing to cut, and cutting it threw away what the stream had said before the symbol's first row. `asof(p, x)` and `fill(p, x)` now read the whole stream. The cut still applies wherever the stream gives rows. `docs/20-real-stocks.md` has the case.*

### Stocks that only one panel has

Milestone 17 also said that when two panels meet, a symbol only one of them has is dropped. Suppose panel `a` has had stock B all day and panel `b` gets B at 14:00. Then `a + b` has rows for B from the morning on a day when `b` will get B later, and no rows for B on a day when it will not.

So two panels are matched symbol by symbol over every symbol either has, and a symbol that one side lacks counts as having no rows there. The sum then has B's morning rows either way, with missing values, which is honest.

This changes a definition that milestone 17 stated. Nothing had been built on it.

## A fifth, found by the test

With those four fixed, the changed-future test passed on three seeds. Then it was made stronger, to allow a whole panel to stop early, which the reach rule is supposed to make harmless. On seed 0 it failed at once on this:

```
input flow : Panel[bar 1s, lag -1min]
feature w = bar(across(flow, present(flow), sum), 2s, std)
```

`across(flow, ..., sum)` is a stream, and `bar` on a stream runs to the stream's own last row. But this stream has a row wherever the panel has one, so where it stops is where the panel stops. It was the second leak again, wearing a stream's type.

The compiler now tracks whether a stream has a panel anywhere behind it. If it has, its bars run to its reach, like a panel's. A stream with no panel behind it keeps the old rule, so nothing from before milestone 17 changed.

## What across computes

`across(p, u, MODE)` looks at one bar at a time. The group at a bar is the symbols that are members of `u` at that bar and have a value in `p` at that bar.

For `rank`, `demean` and `zscore` the result is a panel with exactly the rows of `p`. A symbol that is not in the group at a bar has a missing value there. It keeps the row. That is the rule about rows again: if non-members lost their rows, the rows of the result would depend on who is a member, and its bars would depend on who is a member later.

For `mean`, `sum` and `count` the result is a stream with a row at every bar where any symbol of `p` has a row, members or not. `count` is 0 when nobody is in the group, and the other two are missing.

- `demean` is the value less the group's mean.
- `zscore` is that divided by the group's standard deviation, which divides by one less than the number in the group, as everywhere else. A group of one has no spread, so the result is missing.
- `rank` runs from 0 for the smallest value to 1 for the largest. Equal values share the mean of their positions. A group of one gets 0.5.

A group whose values are all the same has exactly that value as its mean and exactly zero as its spread. This is the rule days 11 and 12 made for z-scores and windows, applied across stocks. Three stocks at 0.1 add up to 0.30000000000000004 in floating point, so without it their mean is not 0.1, their `demean` is not 0, and their `zscore` is a tiny number over another tiny number.

`top(p, n)` takes the n largest values at each bar. Equal values go to the symbol whose name sorts first. A symbol with no value is never chosen.

`ever(p)` lists a symbol at every bar if it has a value anywhere in `p`.

## The argument for rows

Milestone 18 said the lag rules for `present` and `top` rest on a condition about rows and promised the argument once the definitions were built. Here it is.

Write Rows(e, i) for the set of timestamps at which symbol i has a row in panel e, and Rows(x) for a stream. As before an input row is (s, k, u), L_s is the declared lag of input s, and G is the end of the sample.

The claim, for a panel e with lag L. For every symbol i and time t, whether t is in Rows(e, i) is decided by G and by the input rows with

$$u + L_s \le t + L.$$

"Decided by" means that two samples which agree on G and on those rows agree on whether the row exists.

An input panel p. The row of symbol i at t is itself an input row, with u = t, and

$$t + L_p \le t + L_p.$$

This is the one place an assumption about the data comes in: the declared lag of a panel has to cover the existence of its rows as well as their values.

A function that keeps the rows of its series: `rolling`, `zscore`, `fill` with a number, a minus sign, arithmetic with a number. The rows are those of the series, and the lag is the same or later. A later lag only adds rows to what may be used, so the claim still holds.

`shift(e, d)`. A row at t exists exactly when e has a row at t - d:

$$t \in \mathrm{Rows}(\mathrm{shift}(e, d), i) \iff t - d \in \mathrm{Rows}(e, i).$$

By the claim for e that is decided by rows with

$$u + L_s \le (t - d) + L = t + (L - d),$$

and L - d is the lag of the shift. `lead` is the same with the sign turned.

Two panels a and b. The rows are those either side has,

$$\mathrm{Rows}(a + b, i) = \mathrm{Rows}(a, i) \cup \mathrm{Rows}(b, i),$$

with a symbol that is absent counting as no rows. Each part is decided within its own lag, and both lags are at most the later one, which is the lag of the sum. For `asof(a, b)` and `fill(a, b)` the rows are those of a alone.

A stream x beside a panel p. For symbol i the rows are among those of x and of p for i, and only from the first row of p for i onward:

$$\mathrm{Rows}(x + p, i) = \{\, t \in \mathrm{Rows}(x) \cup \mathrm{Rows}(p, i) \;:\; \mathrm{first}(p, i) \le t \,\}.$$

The new condition says that p has some row for i at a time v with v ≤ t. Whether p has a row at v is decided by rows with

$$u + L_s \le v + L_p \le t + L_p,$$

so the condition is decided within the lag of p.

`bar(e, d, f)` of a panel e, stamped at the end. Symbol i has a bar stamped T exactly when two things hold. Its first row is at or before T, and T is no later than the bar that holds the reach of e:

$$T \in \mathrm{Rows}(\mathrm{bar}(e), i) \iff \mathrm{first}(e, i) \le T \ \text{ and } \ T \le \lceil \mathrm{reach}(e) \rceil_d.$$

The first is decided within the lag of e, by the same step as for a stream beside a panel. The second involves only reach(e), which is computed from G and the text of the program. No row is involved in it at all.

Stamped at the start, the bar stamped T holds the rows after T up to T + d, so it exists when the first row is at or before T + d. That is decided by rows available d later, and d later is the lag the rule already gives a start-stamped bar.

`across`. With `rank`, `demean` or `zscore` the rows are those of p. With `mean`, `sum` or `count` they are the rows any symbol of p has. Either way they are decided within the lag of p, and the universe does not come into it.

A stream with a panel behind it, put into bars: the same as a panel's bar, for one series.

That covers every way of making a panel. The claim holds for all of them.

Now `present(p)`. Symbol i is a member at t when p has a row for i at t and the value in it is not missing. The first is decided within the lag of p by the claim just proved. The second is decided within the lag of p by the claim about values from milestone 17. So is how the values at t compare, which is all `top` adds. That is the statement milestone 18 needed.

Two things this argument leans on, said plainly. It treats the end of the sample as known, which the next section is about. And it has not been checked by a machine. What follows it here is a test built to break it.

## The end of the sample

Every bar of a panel depends on G, the moment the last row of the sample arrives. G is in the future for most of the day.

It is one number, it is the same for every stock, and it carries no news about any of them: the last bar of the day is the last because the data ends there. Run live, the data ends now, and the bars run to now.

The changed-future test holds G fixed between its two samples. It is the one thing about the future the two samples must share. Before this milestone the test held the end of every input fixed. For a panel it now holds nothing fixed except through G: any stock may stop, and all of them may.

A plain stream, with no panel behind it, still runs its bars to its own last row, as it has since day 11. So for programs with two streams that end at different moments the older limit stands, and the test still holds each stream's own end fixed. Running a stream's bars to the end of the sample too would remove that limit and would change numbers from days 11 to 16 that are written down in many places. It was left alone and is a decision for later.

*Note added at milestone 53: it was not only a limit of the test but a leak, and a stream's bars now run to its reach too. `docs/53-where-a-stream-stops.md` has the case.*

## Generated code

A panel is a Python dict from symbol to Series. A universe is a dict from symbol to the DatetimeIndex of the bars at which the symbol is a member.

A function of one stream is generated for a panel as the same pandas, inside a call that runs it for each symbol:

```
a = hto_rt.each(p, lambda s_: s_.shift(freq=pd.Timedelta("1s")))
c = hto_rt.each(p, lambda s_: s_.rolling(pd.Timedelta("5s"), closed="right").mean())
```

The text after `lambda s_:` is, character for character, what the generator writes for a stream named `s_`. So the pandas a stock gets is the pandas that days 10 to 16 tested.

Two series with a panel among them go through `hto_rt.pair`, which is where the matching of symbols and the cut at a symbol's first row live:

```
excess = hto_rt.pair(ret_1s, index_ret, lambda a_, b_: a_ - b_)
```

A number beside a panel needs no pairing: `hto_rt.each(p, lambda s_: s_ * 2)`.

`bar` on a panel, `across`, `present`, `top`, `ever` and moving a universe are single calls into the runtime module, where each definition is written once.

The names `s_`, `a_`, `b_` and `end_` cannot collide with a name from the program. A name in the program that ends in an underscore gets a second one in Python, so a program's own `s_` is `s__`.

The generator has to know which expressions are panels. It works that out from the checked types of the names, with a small function that follows the checker's rules without checking them. The checker and the generator can therefore disagree in principle, and the tests are what says they do not.

A panel input with no symbols at all is refused when the generated code runs. With no symbol there is no index to say what timestamps look like here, the time zone included, and pandas will not combine an index that has a time zone with one that has none. A symbol with no rows is fine.

## The test that many stocks were built for

`scripts/diff_emit.py` now does everything twice: once for programs with single streams, drawn exactly as on day 16, and once for programs with a panel, from random numbers of their own.

For the second, the data has one to four stocks. Some appear around the cut time and some stop around it. Then a second sample is made that agrees with the first on every row available by the cut and differs after it, and for a panel "differs" now includes the cast: a stock may stop at the cut, carry on, stop and come back, or appear for the first time, and a stock nobody had heard of at the cut may be added. In about one case in seven every stock in the panel stops at the cut.

Every output row the checker says was known by the cut has to be identical in the two runs, and has to exist in both.

There is also a check written by hand, `check_stocks_that_come_and_go`, with two days that agree up to 10 seconds. On the first day every stock in the panel has stopped by 8 seconds. On the second they trade on, and a new stock appears at 15 seconds. A second panel gains a stock at 14 seconds on the second day only, a universe lists members after the cut on the second day only, and a panel that arrives already in bars stops at 8 seconds on the first day. Twelve features are built on bars and on universes made from rows, each in a different way. None may differ at or before 10 seconds. One label uses `ever` and has to differ, or the check would be blind.

### Does the test see the leaks?

The reference interpreter and the runtime could agree with each other and both be wrong. So each of the wrong definitions above was put into both at once, so that the values still agree, and the test was run on seeds 0, 1 and 2.

| Wrong definition, in both | With the hand-written check | Random programs only |
|---|---|---|
| Bars stop at each stock's own last row | fails on 3 of 3 | fails on 3 of 3 |
| Bars run to the last row of their own panel | fails on 3 of 3 | fails on 3 of 3 |
| A stream beside a panel is read from its start | fails on 3 of 3 | fails on 3 of 3 |
| Two panels keep only the symbols both have | fails on 3 of 3 | fails on 3 of 3 |
| Bars of a stream made from a panel stop at its last row | fails on 3 of 3 | fails on 1 of 3 |
| `across` gives rows only where the stock is a member | fails on 3 of 3 | not measured |

"Fails" is the right outcome here. The last line is caught by a different check, one that compares the rows of `across` with rows worked out by hand, before the changed-future test gets to it. So this table does not say whether the changed-future test alone would see it. An earlier version of the experiment, before the reach rule existed, did measure that: random programs missed it on 3 seeds of 3 and the hand-written check caught it on all 3.

On one seed the second line fails by an error and not by a difference: the runtime found a row past the reach it had been given and refused to go on.

Before the test was allowed to stop a whole panel, random programs caught the fourth line on 2 seeds of 3. The stronger test catches it on all 3.

The fifth line is the reason the hand-written check exists. Random programs alone would have let it through two times in three.

## What else the checks found

A long run found a crash: a panel with no symbols gave `across` a table with no time index. That is the refusal described above.

Another long run found a difference in values on `zscore(100 / p, expanding)`. Stocks that are level with one another are made on purpose in this test, which puts exact zeros in the data, and 100 over zero is infinite. pandas and the reference interpreter are known to part ways on windows that hold an infinite value, and the test has always set such data aside when an output is infinite. For programs with a panel it now also sets aside data where an infinite value was made and used up inside an expression. That is a hole in the test and not a fix to the code: what the generated code does with an infinite value inside a window is whatever pandas does.

The planted-bug run of milestone 18 hung once, with no time limit to stop it. The runner now gives each check 1,800 seconds and reports a check that did not finish as no result for that bug, which is counted as not caught.

A trial of the new planted bugs was run at one point while a hand-written test program was invalid, so every check failed for a reason of its own and three bugs looked caught that had not been tested. The full run is safe from this, since it first requires every check to pass on an untouched copy. The trial script does not, and those three were run again after the fix.

## How it was checked

The expect tests went from 181 to 189. Two that pinned the generator's refusal of a panel are gone, and ten are new: the generated code for a function of one stream on a panel, for a number beside a panel, for two series paired, for `bar` on a panel, for `across` and the universes, for the reach written into each bar over a panel, for a program that needs no end of sample, for names that resemble the lambdas' names, and two whole programs, one of them the example.

The lexer, parser and checker did not change, and their comparisons with the references print exactly what they printed at milestone 18.

The generated-code test, on seeds 0, 1 and 2. For single streams it draws what it drew on day 16 and compares 142,095, 140,692 and 155,815 value rows, the same numbers. For programs with a panel it runs 215 on each seed, which is twelve hand-written programs and the example on five samples each and then 150 random ones: 51,712, 56,331 and 55,876 value rows agree with the reference, and with the future changed 20,361, 21,236 and 20,798 rows before the cut are identical while 854 of 953, 859 of 946 and 949 of 1,045 outputs change after it. Treated as features, 88 of 201, 87 of 196 and 103 of 190 late outputs show their leak. Seeds 0 and 1 give the same counts on pandas 2.3.3.

Three longer runs of 3,000 on seeds 8, 9 and 10 pass on the final code, with 1,560 panel programs each: 224,904, 227,947 and 243,984 value rows, and 88,987, 93,608 and 96,844 rows before the cut identical. A run of 1,000 on seed 5 passes on pandas 2.3.3. Runs like these are what found the crash on a panel with no symbols and the infinite values.

Fifty-one bugs were planted for this milestone, 22 in the generator and 29 in the runtime, and two from milestone 17 that broke the generator's refusal were removed with the refusal, making 358. Eighteen older ones had to be pointed at new text. The new ones include each of the leaks above as a bug in the runtime or the generator alone, `present` generated as `ever`, and each rule for how far a series reaches left out in turn.

A trial of the new ones missed two. One made the generator take an `across` count for a panel, which only shows when that count is used in further arithmetic, and no hand-written program did that. The other made a start-stamped bar reach as far as an end-stamped one, which only shows in a bar of a start-stamped bar over a panel. Both have hand-written programs now. A third, a lambda that could capture a name from the program, was caught by an expect test only, and has a program too.

In the full run all 358 were caught. It took 3,463 seconds in the sandbox, with no check hanging or timing out. All 51 new ones are caught by the generated-code test, which is the only check that runs the code, and 21 of them by the expect tests as well.

The real-data check and the demo check print what they printed at milestone 18 on both pandas versions, apart from timings. They use single streams, and nothing in their path changed except a comment at the top of the generated file. None of this has been run on the Mac.

## Known limits

Nothing here has been run on real data with many stocks. That is milestone 20. Every panel so far has had one to five invented stocks.

The argument for rows is on paper. The test built to break it found five things, which says the test works and also that the first drafts of these definitions were wrong five times.

The end of the sample is taken as known. A plain stream's bars still run to that stream's own last row. *(No longer, since milestone 53.)*

A file of survivors still passes, and so does a universe input with a false declared lag.

Speed has not been looked at. `across` builds a table with a column for each stock at every call, and `each` runs a Python lambda for each stock. With a few thousand stocks and a day of one-second bars this may be slow or large.

The generator works out which expressions are panels by itself, apart from the checker.

Data with an infinite value inside a window is set aside by the test.

## Questions worth being able to answer

**What does a panel look like when the code runs?**
A dict from symbol to pandas Series. A function of one stream is the same pandas run once for each symbol.

**What is the rule about rows?**
Which rows a result has depends only on which rows its inputs have and on when the sample ends. It never depends on values, on who is a member of a universe, or on where a stock's or a panel's data stops. And a stock has no rows from before its own first row.

**Why does that matter?**
`present` builds a universe from which stocks have a value at each bar. If having a row depended on the future, that universe would too, and its type would still say it is known on time.

**Why do a panel's bars not stop at each stock's last trade?**
Then having a bar would mean the stock trades again at or after it. A count of zero in an empty bar is a value, so `present` would list exactly the stocks with a future.

**Why not stop at the panel's own last row?**
Where a panel's rows stop is the panel's future, just as where a stock's rows stop is the stock's. The bars run to a moment worked out from the end of the whole sample and the program text, which no row of the panel can move.

**What is the end of the sample, and is it not the future too?**
The latest row of any input. It is the future, and it is one number, the same for every stock, that says only where the data stops. The test holds it fixed. Live, it is now.

**What happens when two panels have different stocks?**
The result has every stock either one has. A stock one side lacks counts as having no rows there.

**What happens when a stream meets a panel?**
For each stock the stream is cut to start at that stock's first row, and then the two are combined as two streams. Otherwise a stock would be handed rows from before it existed.

**How do you know the test can see these leaks?**
Each wrong definition was put into the runtime and the reference interpreter together, so their values still agreed, and the test failed on all three seeds for all six. Without the hand-written check, random programs missed one of them two times in three.

**What did the test find that reasoning had not?**
That a stream made from a panel by `across` stops where the panel stops, so its bars leaked in the same way a panel's had. It showed up on the first seed once the test was allowed to stop a whole panel.
