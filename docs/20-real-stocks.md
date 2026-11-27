# Milestone 20: two hundred real stocks

Milestone 19 made programs with many stocks run, on invented data with one to five stocks. This one runs them on a real day: 200 NASDAQ stocks on 30 January 2020, from the same tape as the thin stocks of day 13.

Three things came out of it. The compiled program agrees with a hand-written version on all 31 million rows. One definition from milestone 19 was wrong and real data showed it before a single comparison had run. And the measurement the plan asked for, what a list of stocks made with hindsight is worth, has a number.

## Which stocks

The rule was written into `scripts/export_panel.py` before any result was looked at.

Take every common stock listed on NASDAQ. Keep those with at least one execution against a displayed order that counts towards `flow`. Sort them by the number of such executions, and by symbol where the numbers are equal. Take 200 at evenly spaced places in that order, the first and the last included.

That day 2,392 common stocks were listed and 2,301 of them had such an execution. The 200 run from ALGR, with one execution all day, to MSFT, with 84,125. The median of the candidates has 387 and the median of the 200 has 394. So this is not a panel of big stocks. Half of it trades about once a minute or less.

Day 13 reported 2,302 candidates, one more. It did not ask for an execution to be printable, and one stock that day, SSPK, had only executions that were not. The count here follows the rule `flow` itself uses.

The rule has hindsight in it, and it should be said here and not left to be found: a stock is only a candidate if it trades at some point that day. That is a universe built from the whole sample. It is the kind of list the language refuses in a feature, made outside the language, in a script, where the checker does not see it. Milestone 18 said a file of survivors passes. This is one.

The index stream is the mid-quote of QQQ, exported under the same rules as any stock.

In all the panel has 277,635 rows of `mid` and 223,206 of `flow`. It lives in `demo/data/panels/`, which git ignores.

## What real data found before anything ran

The plan was to compare the compiled program with a hand-written version, as days 12 to 16 did for one stock. `scripts/many_by_hand.py` is that version. It puts every stock on one table, a row for each second and a column for each stock, and works in rows.

Writing its line for the index return is where milestone 19's mistake showed. The program says

```
let index_1s  = asof(clock, index)
let index_ret = index_1s / shift(index_1s, 1s) - 1
```

with `clock` a panel and `index` a stream. By hand that is obvious: at each of a stock's seconds, the latest index level. Milestone 19 had ruled that a stream beside a panel is cut to start at the stock's first row, in every function. So a stock that first trades at 10:15:07 was read the index only from 10:15:07 on. At its first bar there was no index row yet in that sliver, the level was missing, and so was the next second's index return.

That is wrong, and not a matter of taste. The cut exists because of rows: a stock must not be handed rows from before it existed. In `asof(panel, stream)` the panel gives every row and the stream is only looked up. What the index said a second before the stock's first trade is the past. Nothing about it leaks.

So the rule is narrower now. The stream is cut where it gives rows: in arithmetic, and where it stands first in `asof` or `fill`. Where it stands second in `asof` or `fill` it is read whole. The generated code says which is which:

```
mid_1s   = hto_rt.pair(clock, mid, lambda a_, b_: hto_rt.asof(a_, b_))
index_1s = hto_rt.beside(clock, index, lambda a_, b_: hto_rt.asof(a_, b_))
```

The argument about rows in milestone 19 is untouched, since the rows of the result did not change. Only values did.

This was found by writing the second opinion, not by running it. The test of milestone 19 could not have found it: the runtime and the reference interpreter had the same rule, and the rule leaked nothing. It was simply not what `asof` means. A check with rows worked out by hand now pins it, in `scripts/diff_emit.py`.

## The checks on the real day

`scripts/diff_panel.py` does five things.

**The export.** It runs the exporter again into a scratch folder and requires the same files that are on disk. It chooses the stocks again from a second count of the tape, made from the raw bytes without numpy, and requires the same 200. And for five stocks and the index it compares every exported row with a second reading of the tape, the one day 12 wrote. All agree.

**By hand.** The compiled `many_stocks.hto` on the whole day gives 7 outputs with 31,363,813 rows in all. None is infinite. The hand-written version has the same rows for every stock in every output, and the largest difference in any value is 0.

Before trusting that zero, three changes were made to the generated code one at a time: cutting the index as milestone 19 did, a `top` of 99 in place of 100, and a spread over 59 seconds in place of 60. The comparison failed on each, in the output it should.

**The reference.** On nine stretches of four minutes and eight stocks, from the most traded down to a thin one, the compiled program and the reference interpreter agree on all 77,630 rows. The reference cannot do the whole day. For these runs `top(trades, 100)` is rewritten to a `top` of 3, since a hundred out of eight would choose everybody.

**The promise.** Ten cut times. At each a second day is made that keeps every row up to the cut and differs after it. Across the ten, 689 times a stock stopped at the cut or was removed because its first trade came later. All 160,554,742 rows known by the cut stayed identical, values and existence both. The label, read as a feature, showed its leak at all ten cuts.

**Time.** One run of the compiled program over the whole day took 8.0 seconds in the sandbox, and 7.7 on pandas 2.3.3. One machine, one day.

The same check passes in its short form on pandas 2.3.3 with the same counts.

## What a list made with hindsight is worth

### Why the first idea measured nothing

The plan said to compare an honest universe with a whole-day one. The obvious pair is `present(p)` and `ever(p)` on the same panel, and they give exactly the same comparison. `across(p, ever(p), demean)` takes in a stock at a second only if it is a member and has a value in `p` there. A stock that has not traded yet has no row in `p`. So being on the whole-day list changes nothing for it.

That is the row rule of milestone 19 doing its job. On data that begins at each stock's first trade, a list made from a panel cannot reach back before the panel's own rows. Hindsight needs a list that says more than the panel does.

### The lists

`examples/whole_day_universe.hto` makes three lists from the same trades. A stock is called active when it has traded in at least 20 different seconds of the last ten minutes.

```
let seconds_traded = rolling(bar(flow, 1s, sum), 10min, trailing, count, 20)

let active_now    = present(seconds_traded)
let active_so_far = present(rolling(seconds_traded, 420min, trailing, count, 1))
let active_ever   = ever(seconds_traded)
```

`active_now` is the stocks that are active at that second. `active_so_far` is those that have been active at some point up to then. `active_ever` is those that are active at some point in the day, before or after. The third is what a liquidity filter gives when it is run over a whole day of data and the result is used from the open: "keep the stocks that traded enough today".

The checker gives the third the lag `future`. Written as a feature, the count of its members is refused:

```
wd.hto:39:18: error: feature reads the future
  feature `n_ever` has lag `future`, and a feature needs a lag of zero or less
  cause : ever(...) at 31:19 uses the whole sample
  hint  : use `present`, which lists the symbols that have a value at each bar
```

So everything built on it in the example is a label, which is how the demo of day 15 got its leaky numbers too.

### The measurement

`scripts/demo_universe.py` first counts all three lists a second way, on one table, and requires them to equal what the compiled program returns at every second for every stock. Then, once a minute from fifteen minutes after the open to ten minutes before the close, it puts every stock with a price into one of four groups and looks at what the stocks in each do over the next five minutes.

111 of the 200 stocks are on the whole-day list.

| Group | Stocks, on average | Mean size of the next 5 minute return | Share whose price moves |
|---|---|---|---|
| Active now | 29.2 | 0.167% | 96.3% |
| Active earlier today, not now | 39.3 | 0.178% | 78.5% |
| On the whole-day list, not active yet | 42.5 | 0.169% | 78.3% |
| Never active that day | 83.2 | 0.120% | 26.8% |

The third row is the leak. On average 42.5 stocks are on the whole-day list for one reason only: something they have not done yet. At 10:00 in New York the honest list of stocks active so far has 42 names and the whole-day list has 111.

Those 42.5 stocks behave like stocks that have already been active, and not like the 83 that never are. Their price moves in the next five minutes 78 times in 100, against 27 in 100.

Across every stock and minute together, the correlation between being on a list and the size of the next five-minute return is +0.024 for the stocks active now, +0.058 for the stocks active so far, and +0.084 for the whole-day list. The list with hindsight goes with future movement about one and a half times as strongly as the best honest list here.

*Note added at milestone 22: the last sentence of that paragraph did not survive a fair baseline and is withdrawn. An honest list with a test of 5 seconds has a correlation of +0.092, above the whole-day list's +0.084, and 40.2 of the 42.5 stocks are already on it. `docs/22-a-fairer-baseline.md` has the measurement.*

### How far to trust it

The measurement was written down before the first run, with two lists and three groups. The first run showed that the middle group mixed stocks that had been active earlier, which anyone could know, with stocks that had not been active yet. `active_so_far` was added and the group was split. That is one change made after seeing numbers, and it is recorded in the script.

One day, 200 stocks. The correlations are with the size of a move and not its direction. None of this is a profit.

The largest caveat is about what the comparison is against. The stocks that become active later are, mostly, stocks that trade more all day. A looser honest filter, say five seconds with a trade in ten minutes, would pick many of them up without any hindsight. So "+0.084 against +0.058" is the gap to these two honest lists and not to the best honest list anyone could write. That narrower gap was not measured.

"Share whose price moves" is partly a property of this data. The mid here is only known at executions, so a stock that does not trade does not move.

And the 200 are themselves a whole-day list, as said at the top.

The group table is computed once, by the script. The three lists are checked by a second count. The arithmetic on top of them is fifteen lines with no second route.

## What else was found

**A check killed for memory looked like a bug caught.** The check on 200 stocks held 4.7 GB at its peak. Two of them at once, in a trial of the planted bugs, ran the sandbox out of memory, and the system killed one. The planted-bug runner counts a check that fails as a bug caught, and a killed check fails. The runner now reports a check stopped by a signal as no result, runs the heavy checks one at a time, and the check frees the tape once the export has been compared, which brought the peak of its short form to 2.9 GB. This is the same kind of fault as the hang of milestone 18 and the invalid test program of milestone 19: three ways now for a planted bug to look caught when it was not tested.

**`present` and `ever` on one panel are the same list in a comparison.** Described above. It was not expected and it is a good sign about the row rule.

## How it was checked

The expect tests are still 189. Three changed, where the generated code for `asof` or `fill` with a panel first and a stream second now calls `hto_rt.beside`, and the new example joined the lists of example files in two more.

The lexer, parser and checker agree with their references on ten example files and 9,000 random programs each, with the counts of milestone 18, since none of the three changed.

The generated-code test on seeds 0, 1 and 2 compares the same value rows as at milestone 19: 142,095, 140,692 and 155,815 for single streams and 51,712, 56,331 and 55,876 for programs with a panel, with 20,361, 21,236 and 20,798 rows before the cut identical. It has one more hand-written check, for a panel reading a stream.

The single-stock real-data check and the demo check print what they printed at milestone 19, apart from timings, on both pandas versions. `scripts/diff_panel.py` passes in full on pandas 3.0.5 and in its short form on 2.3.3, and `scripts/demo_universe.py` prints the same table on both.

Seventeen bugs were planted for this milestone, making 375. Two are in the compiler and runtime: a panel cutting a stream it only reads, in the generator and in the runtime. Fifteen are in the new scripts, eight in the exporter and seven in the hand-written version, and are run against `scripts/diff_panel.py` in its short form, when the panel and its tape are at hand. One older bug had to be pointed at new text.

A trial of the eighteen caught all of them, after first requiring the check to pass on an untouched copy. In the full run all 375 were caught. It took 4,299 seconds in the sandbox, with no check hanging, timing out or being stopped by a signal. The fifteen in the new scripts were run one at a time.

## Known limits

One day. 200 stocks out of 2,301, chosen to span the range and not to be typical of any strategy's universe.

The 200 are chosen with hindsight, in a script, outside the checker.

Speed was measured at 200 stocks only. The check needed 2.9 GB for them in its short form. All 2,301 would be about eleven times the rows, and that was not tried.

The group statistics of the hindsight measurement have no second route.

The mid-quote is sampled at executions, as since day 12.

None of this has been run on the Mac.

## Questions worth being able to answer

**How were the 200 stocks chosen?**
By a rule fixed first: NASDAQ-listed common stocks with at least one execution against a displayed order that day, sorted by how many, taken at evenly spaced places from the least traded to the most.

**Is that choice free of hindsight?**
No. A stock is only a candidate if it trades at some point that day. It is a whole-day list made in a script, and the checker cannot see it.

**What did real data find?**
That a stream a panel only reads should not be cut at the stock's first row. Every stock was losing the index level it should have read at its first bar. It was found while writing the hand-written version.

**Why had the tests of milestone 19 not found it?**
The runtime and the reference had the same rule, and the rule leaked nothing. It was the wrong meaning for `asof`, not a look-ahead. Only something written from the meaning, by hand, could disagree.

**How do you know the compiled program is right on the real day?**
A hand-written version on one big table agrees on all 31,363,813 rows with a largest difference of zero, and three deliberate changes to the generated code each broke that agreement. The reference agrees on nine short stretches. With the day changed after ten cut times, 160 million rows known by the cut stayed identical.

**What is a whole-day list worth?**
On this day it named, on average, 42.5 stocks that had not yet been active. Their price moved in the next five minutes 78 times in 100, against 27 in 100 for stocks that never became active. Being on the list had a correlation of +0.084 with the size of the next move, against +0.058 for the best honest list in the example.

**What is the weakest part of that number?**
The baseline. A looser honest filter would catch many of the same stocks, and the gap to that was not measured. And it is one day.

*Note added at milestone 22: it has now been measured, and the gap closed. See `docs/22-a-fairer-baseline.md`.*

**Why do `present(p)` and `ever(p)` give the same comparison of p?**
A stock is only compared at a second where it has a value in p. A stock that has not traded yet has no row there, so being on the whole-day list changes nothing for it. Hindsight needs a list that says more than the panel it is used with.
