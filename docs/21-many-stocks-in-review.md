# Milestone 21: many stocks, in review

Milestones 17 to 20 took the language from one stock at a time to many. This walkthrough adds nothing to the code. It puts those four in one place, in the order you would explain them to someone, with the three arguments you should be able to write on a whiteboard and a plain account of what went wrong on the way.

Read it with the four walkthroughs beside you only if a section leaves you unsure. It is meant to stand without them.

## The whole thing in a paragraph

Before milestone 17 every stream in a program was one stock, so the language could catch a centred window or a bar stamped with its start time, and could say nothing about the oldest leak in equity research: choosing which stocks to look at with knowledge of how the day or the decade turned out. Four milestones changed that. A `Panel` is one stream for each stock. A `Universe` is the list of stocks that count at each bar, and it has a lag of its own, which is the idea the rest hangs on. `across` compares stocks over a universe and is as late as the later of its two inputs. A universe built from the whole sample has no finite lag, so no feature can use it. Programs with panels compile to pandas and run. On one real day of 200 stocks the compiled program matched a hand-written one on all 31 million rows.

## The one idea

Every earlier rule was about a value: how long after its timestamp is this number known. The new idea is that a list has the same property. "The stocks trading now" is known now. "The stocks that will have traded by the close" is known at the close. Both are sets of symbols at each moment, and a plain list of names cannot tell them apart. A type with a lag can.

Once a list has a lag, survivorship stops being a habit to be careful about and becomes arithmetic. A comparison across stocks reads two things, the values and the list. It is as late as the later one. If the list is late, the comparison is late, and the compiler already knows what to do with a late feature.

## The four milestones

**17, the types.** `Panel[GRID, lag D]` and `Universe[bar D, lag D]` were added, and every existing function was allowed to take a panel wherever it took a stream. No lag rule changed, and the reason is worth remembering: a function on a panel is the same function run for each stock, and nothing in milestone 17 let one stock's result read another stock's rows. So the proof for one stream is the proof for each stock. Nothing compiled yet.

**18, comparing.** `across(p, u, MODE)` compares the values of panel p over the members of universe u at each bar. `present(p)` and `top(p, n)` build a universe from a panel, with the panel's lag. `ever(p)` builds one from the whole sample, with lag `future`. This is where the new argument lives, and where a universe from hindsight became a type error. Still nothing compiled.

**19, running.** Panels compile. A panel is a dict from symbol to pandas Series. The lag rules did not change at all. What had to be settled was which rows a result has, and five definitions that looked natural turned out to leak the future through the existence of rows. Fixing those is most of what milestone 19 is.

**20, a real day.** 200 NASDAQ stocks on 30 January 2020. A sixth definition was corrected. The compiled program matched a hand-written one on every row. And the leak the whole design is about was measured.

## Three arguments to know by hand

Each is given twice: first the short way, which is how you would say it aloud, and then in full, a line at a time.

The notation is the same in all three. An input row is (s, k, u): input s, symbol k, time u. L_s is the declared lag of input s. A panel p has lag L_p when every input row behind its value for any symbol at time t satisfies

$$u + L_s \le t + L_p.$$

In words: everything the value at t was computed from had arrived by t + L_p.

### 1. Why across takes the later of two lags

**The short way.** The result at a bar is computed from the values at that bar and from who is in the group at that bar. Everything behind the values arrived within the panel's lag. Everything behind the membership arrived within the universe's lag. So everything behind the result arrived within the later of the two.

**In full.** Let p be a panel with lag L_p and m a universe with lag L_m. Write D(p, j, t) for the input rows behind the value of p for symbol j at time t, and D(m, t) for the input rows behind who is a member of m at time t.

The result for symbol i at time t is computed from the membership at t and from the values of p at t. So every row behind it is behind one of those:

$$D(\mathrm{across}(p, m, h), i, t) \;\subseteq\; D(m, t) \,\cup \bigcup_{j} D(p, j, t).$$

Take any row (s, k, u) on the left. It is in one of the two parts on the right.

If it is behind a value of p, the panel's lag gives

$$u + L_s \le t + L_p \le t + \max(L_p, L_m).$$

If it is behind the membership, the universe's lag gives

$$u + L_s \le t + L_m \le t + \max(L_p, L_m).$$

Either way

$$u + L_s \le t + \max(L_p, L_m),$$

which says the result has lag max(L_p, L_m).

Neither lag can be left out, because a rank moves when a value moves and also when a stock joins or leaves the group.

The line to point at is the union over j. In milestone 17 every row behind a stock's result belonged to that same stock. Here the rows of every stock are behind it. That union is the whole difference between a function of one stock and a comparison.

### 2. Why ever has no finite lag

**The short way.** Whether a stock is on the list depends on whether it has a value at any time, including after any moment you name. Two days that agree up to that moment and differ after it give different lists. So no amount of waiting short of the whole day is enough.

**In full.** Suppose `ever(p)` had some finite lag L. Then who is a member at a time t would be decided by the input rows with

$$u + L_s \le t + L.$$

Pick t early in the day. Pick a stock i whose rows all come later than every u that satisfies that.

Now take two days. They have the same rows up to that point. On the first, stock i goes on to have its rows. On the second, it has none.

The two days agree on every row the bound allows. On the first, i is a member of `ever(p)` at t. On the second, it is not.

So the membership at t is not decided by the rows the bound allows. That contradicts the supposition, and it does so for any finite L.

Shifting does not help. `shift(ever(p), 60min)` is still `future`, because an hour less than no bound is still no bound.

### 3. Why a bar's existence does not leak

This is the argument milestone 19 added, and the one most worth being able to do, because it is where the design nearly went wrong.

**The short way.** A stock has a bar stamped T when two things hold: its first row is at or before T, and T is not past where the bars stop. The first is about the past. The second is a moment the compiler worked out from the end of the sample and the program text, with no row of the panel in it. So nothing about the stock's future, or the panel's, decides whether the bar exists.

**In full.** Let e be a panel with lag L, and take `bar(e, d, f)` stamped at the end. Write first(e, i) for the time of symbol i's first row, and reach(e) for the moment the compiler computes that no row of e can be later than.

Symbol i has a bar stamped T exactly when

$$\mathrm{first}(e, i) \le T \quad\text{and}\quad T \le \lceil \mathrm{reach}(e) \rceil_d.$$

Take the first condition. It says e has some row for i at a time v with v ≤ T. Whether e has a row at v was known within the lag of e, so it is decided by input rows with

$$u + L_s \le v + L \le T + L.$$

So the first condition is decided by rows that had arrived by T + L, which is what a lag of L promises.

Take the second condition. reach(e) is built from one number, the end of the sample, by adding and subtracting the shifts in the program and rounding up to bars. No row of e appears in it.

So whether the bar exists is decided by the past of that stock and by one moment that is the same for every stock.

What this replaces is the thing to be able to explain. If the bars stopped at the stock's own last row, the second condition would read T ≤ last(e, i), and having a bar at T would mean the stock has a row at or after T. That is a statement about its future. With `count`, an empty bar holds the value 0, so `present` of those bars would list exactly the stocks that trade again later.

## The rule about rows

All of milestone 19 and the correction in milestone 20 come down to one sentence.

**Which rows a result has is decided by which rows its inputs have and by the moment the sample ends. It is never decided by values, by who is a member of a universe, or by where a stock's or a panel's data stops. And a stock has no rows from before its own first row.**

It matters because of `present`, which turns "has a value at this bar" into membership of a universe. The lag rules are about values. A row that exists because of something later is a leak none of them can see.

Six definitions were wrong before this rule was fully in place. They are worth knowing as a list, because each is something a careful person would have written.

| What was first defined | Why it leaked or was wrong | What it is now | Found by |
|---|---|---|---|
| Each stock's bars stop at its own last row | Having a bar means the stock trades again | Bars run to the reach of the panel | Reasoning, in milestone 18 |
| Bars stop at the panel's own last row | Where a panel stops is also the future | The same | Reasoning, in milestone 19 |
| Two panels drop a stock only one has | A stock's early rows exist only if the other panel gets it later | Every stock either has, missing where one lacks it | Reasoning, then the test |
| A stream is paired with every stock from its start | A stock gets rows from before it existed | The stream is cut at the stock's first row | Reasoning, then the test |
| Bars of a stream made by `across` stop at its last row | The same as the second, in a stream | Such a stream's bars run to its reach | The test, on its first seed |
| A stream is cut even where a panel only reads it | Not a leak: the wrong meaning for `asof` | Read whole where it gives no rows | Writing the hand-written version for real data |

Two of the six were written down in earlier walkthroughs as definitions. One was a fix proposed in the walkthrough before it was built. That is the honest record, and the right way to tell it is that the tests and the second opinions did their job.

## What is tested, and how hard

Nothing here is proved by a machine. The three arguments above are on paper. What stands behind them is tests built to break them.

The main one is the changed-future test. A program is run on a sample, a cut time is chosen, and a second sample is made that agrees on every row available by the cut and differs after it. Every output row the checker says was known by the cut must be identical in the two runs, and must exist in both. For panels, "differs" includes the cast: a stock may stop at the cut, carry on, stop and come back, or appear for the first time, and a whole panel may stop.

The test was itself tested. Six wrong definitions of rows were each put into the runtime and into the reference interpreter at once, so that their values still agreed, and the test was run on three seeds. The six are the five leaks in the table above and one more, an `across` that drops the rows of stocks outside the group. With the hand-written checks all six failed on all three seeds. Without the main one, random programs alone missed one of the six two times in three, and one of them was not measured that way. That is why the hand-written check exists, and it is a fair answer to "how do you know your test works".

The counts at the end of milestone 20: 189 expect tests. The lexer, parser and checker agree with independent Python references on 9,000 random programs each. The generated code agrees with a reference interpreter on about 142,000 to 156,000 value rows per seed for single streams and 52,000 to 56,000 for panels. 375 deliberate bugs are planted one at a time and every one is caught.

On the real day: 200 stocks, 31,363,813 output rows, a hand-written version in agreement on every one with a largest difference of zero, and three deliberate changes to the generated code that each broke that agreement. With the day changed after ten cut times, 160,554,742 rows known by the cut stayed identical.

Three times a planted bug nearly looked caught when it had not been tested: a check that hung and was killed by hand, a trial run while a test program was invalid, and a check killed for lack of memory. The runner now gives no verdict in the first and third cases, and requires every check to pass on an untouched copy before it plants anything.

## What the leak is worth

On the 200 real stocks, a stock was called active when it had traded in at least 20 different seconds of the last ten minutes. A filter run over the whole day keeps the stocks that are active at some point, which is 111 of them, and lists them from the open. That is `ever`, and the checker refuses it in a feature.

Sampled once a minute, an average of 42.5 stocks were on that list without having been active yet. Their price moved in the next five minutes 78 times in 100. For stocks that were never active that day it was 27 in 100. Being on the whole-day list had a correlation of +0.084 with the size of the next five-minute move. For the best honest list in the example, the stocks active so far, it was +0.058.

The sentence to say with it, every time: one day, 200 stocks, the size of a move and not its direction, not a profit, and the comparison is against two particular honest lists. A looser honest filter would catch many of the same stocks, and the gap to that was not measured. One list and one split of a group were added after the first run.

*Note added at milestone 22: that gap has been measured and it closed. Against the best of eight honest lists the whole-day list is behind by 0.008, and the +0.084 against +0.058 comparison should no longer be said. What can be said is in `docs/22-a-fairer-baseline.md`.*

There is a second finding inside that one. `present(p)` and `ever(p)` give exactly the same comparison of p itself. A stock is only compared where it has a value in p, and a stock that has not traded yet has no row there. Hindsight needs a list that says more than the panel it is used with. That is the rule about rows working as intended.

## What it does not do

It does not catch a file of survivors. If the data handed in holds only the stocks that are still listed, every panel is a panel of survivors and every universe built from it is too. The checker sees programs and not files.

It does not catch a false declaration. An input universe declared with lag zero is believed, as a declared lag on a price feed is.

The 200 stocks of milestone 20 are an example of the first. They were chosen by a script from the stocks that traded that day. That is a whole-day list, made outside the language.

It has run on one real day of 200 stocks. All 2,301 were not tried, and the check on 200 needs about 3 GB of memory.

A plain stream's bars still run to that stream's own last row, as they have since day 11. Bringing streams under the reach rule would remove that limit and would change numbers from days 11 to 16.

*Note added at milestone 53: streams are under the reach rule now. The old rule leaked through `asof`, and on the real days no count of rows moved. `docs/53-where-a-stream-stops.md` has both.*

The end of the sample is taken as known. It is one number, the same for every stock, and live it is simply now.

## What can be said, and what cannot

Can say: the language types the list of stocks a comparison runs over, gives that list a lag, and refuses a feature that compares stocks over a list built from the whole sample.

Can say: programs with many stocks compile to pandas, and on one real day of 200 stocks the output matched a hand-written version on all 31 million rows.

Can say: the generated code is tested with stocks appearing and vanishing after a cut time, and six wrong definitions of rows planted in both the code and its reference were all caught.

Can say, and should when asked how it went: six of the first definitions were wrong, and the tests and a hand-written second opinion found the ones reasoning missed.

Cannot say: that it catches survivorship bias. It catches one form of it, the form written in the program.

Cannot say: that typing a universe with a lag is new. Fonseca's paper, which the lag rules follow, lists a survivorship-filtered universe among its test cases, and how it handles it was not seen.

Cannot say: sound, proven or verified. Say tested, and say what the test holds fixed.

Cannot say: that a hindsight list is worth a number in money, or quote +0.084 without the baseline caveat.

*Note added at milestone 22: and cannot say that the whole-day list knew more than an honest list. See `docs/22-a-fairer-baseline.md`.*

## Questions worth being able to answer

**What is a panel, and what is a universe?**
A panel is one stream for each stock, all on one grid with one lag. A universe is the set of stocks that count at each bar, with a lag of its own that says how long after a bar its membership is known.

**Why does a universe need a lag?**
Because "the stocks trading now" and "the stocks that will have traded by the close" are both lists of stocks at each moment, and only the first is known at the time. A lag is what tells them apart.

**What is the lag of `across`, and why?**
The later of the panel's lag and the universe's. The result at a bar is computed from the values at that bar and from who is in the group at that bar, and each of those was known within its own lag.

**Why can `ever` not be given a finite lag?**
Take two days that agree up to any moment and differ only in whether one stock trades after it. They give different lists at an early bar. So the list at that bar is not decided by any bounded stretch of the day.

**Why did no rule change when functions were first allowed on panels?**
A function on a panel is that function run for each stock, and it reads no other stock's rows. So the proof for one stream holds for each stock in turn.

**What is the rule about rows, and why is one needed?**
Which rows a result has depends only on which rows its inputs have and on when the sample ends. It is needed because `present` turns having a row into membership of a universe, and the lag rules only cover values.

**Give one definition you got wrong.**
A stock's bars stopped at its own last trade. Then having a bar meant the stock trades again later, and since an empty bar has a count of zero, a universe built from those bars listed exactly the stocks with a future. The bars now run to a moment worked out from the end of the whole sample.

**How do you know your leak test can see a leak?**
Six wrong definitions of rows were planted in the code and in the reference together, so their values agreed, and the test failed on all six on all three seeds. Random programs alone missed one of them two times in three, which is why there is also a hand-written case.

**What did real data find that the tests had not?**
That a stream a panel only reads was being cut at the stock's first row, so every stock lost the index level at its first bar. The code and the reference had the same rule and it leaked nothing, so no test could object. It showed up when the same computation was written by hand.

**Does this catch survivorship bias?**
One form. It refuses a list of stocks built from the whole sample inside the program. A data file that only holds survivors, or a universe input that is declared as known on time when it was not, passes.

**What is a hindsight list worth?**
On one day of 200 stocks, a whole-day liquidity filter named about 42 stocks on average that had not yet been active, and they moved in the next five minutes 78 times in 100 against 27 in 100 for stocks never active. That is the size of a move, on one day, against two honest lists. A looser honest filter would close part of the gap, and that was not measured.

*Note added at milestone 22: the baseline was measured. An honest filter that asks for 5 seconds with a trade already holds 40 of those 42 stocks and has the higher correlation, so the answer now is that the list could not have been computed live, and that on this day it was worth nothing over a sensibly loose honest one.*

**What would you do next?**
Measure that baseline. Run all 2,301 stocks and see where memory gives out. Decide whether a plain stream's bars should follow the reach rule too. And look for the survivorship that arrives in files, which the language cannot see and a tool beside it might.
