# Milestone 22: a fairer baseline for the hindsight number

## What was fixed before the run

This section was written on 27 November 2026 before any of the code below was run, and is left as it was written. Anything that changed afterwards is listed in the section after the results.

Milestone 20 reported that being on the whole-day list goes with the size of the next five-minute return with a correlation of +0.084, against +0.058 for the honest list of stocks active so far. The honest list used the same test as the whole-day list: 20 seconds with a trade in the last ten minutes. That is the strictest honest list there is to compare against. Someone who could not use the whole day would loosen the test. So the gap of 0.026 may only be measuring that the honest list was held to a test chosen for the other one.

The measurement is repeated with nothing changed except the test. Same day (30 January 2020), same 200 stocks, same minutes (once a minute from fifteen minutes after the open to ten minutes before the close), same outcome (the size of the next five-minute return of the one-second mid), same statistic (the correlation across every stock and minute that has a price and an outcome).

The tests are 5, 10, 15 and 20 seconds with a trade in the last ten minutes. The three looser ones were named before the work started. For each test there are three lists: active now, active so far, and active at some point in the day. That is twelve correlations, eight of them honest.

The headline number is the correlation for the whole-day list at 20, minus the largest of the eight honest correlations. Call it the gap. Milestone 20's gap, against one honest list, was 0.026. Beside it, for each test, the whole-day list at that test minus the list of stocks active so far at the same test.

How sure the gap is: the 200 stocks are drawn again with replacement 2,000 times, with the seed 20200130. In each draw all twelve correlations are computed again and the best honest list is chosen again. The interval runs from the 2.5th to the 97.5th percentile of the gap. Stocks are drawn and not minutes because being on the whole-day list is a fact about a stock and does not change through the day, so there are about 200 separate things here and not 73,000.

How it will be read. If the low end of the interval is above zero, the gap survives a fair baseline on this day. If the gap is zero or below, it is gone, and the claim that a hindsight list knows more than an honest one is withdrawn for this measurement. In between, it is smaller and cannot be told from zero on one day.

One more row is reported and kept out of the headline. A list is a yes or a no, and an honest person also has the number behind it: in how many of the last 600 seconds the stock traded, zero where it has not traded. Its correlation is reported beside the lists. It is counted two ways by hand and does not go through the compiler.

The table of four groups from milestone 20 had only one route. It gets a second: the lists, the prices and the returns worked out again stock by stock in numpy from the exported rows, without pandas alignment and without the compiled program. Membership has to agree at every cell and the table to twelve decimal places.

Every list at every test still has to equal a second count before any number is printed, as at milestone 20.

## What was built

`scripts/fair_baseline.py` runs the measurement at each test. For a test other than 20 it takes the text of `examples/whole_day_universe.hto`, changes the one number in `rolling(bar(flow, 1s, sum), 10min, trailing, count, 20)`, and puts the changed program through the compiler like any other. So every list at every test is a list the checker has typed, and `ever` at 5 seconds is refused in a feature exactly as `ever` at 20 is.

`scripts/demo_universe.py` was split into pieces so that both scripts use the same code to compile, to run, to check the lists and to make the tables. It prints what it printed at milestone 20, character for character, on both versions of pandas.

## What the run showed

The correlation of each list with the size of the next five-minute return, across 365 minutes and the stocks with a price at each:

| Test | Active now | Active so far | Whole-day list | Whole day minus so far | Stocks on the whole-day list |
| --- | --- | --- | --- | --- | --- |
| 5 seconds | +0.068 | +0.092 | +0.115 | +0.023 (-0.003 to +0.048) | 169 |
| 10 seconds | +0.051 | +0.090 | +0.123 | +0.033 (+0.008 to +0.059) | 142 |
| 15 seconds | +0.033 | +0.065 | +0.096 | +0.031 (+0.002 to +0.066) | 119 |
| 20 seconds | +0.024 | +0.058 | +0.084 | +0.026 (-0.003 to +0.057) | 111 |

The best of the eight honest lists is the stocks active so far at 5 seconds, with +0.092. The whole-day list at 20 has +0.084. The gap is -0.008, and with the stocks drawn again it runs from -0.056 to +0.026.

By the reading fixed beforehand, the gap is gone. An honest list that asks for 5 seconds with a trade goes with future movement at least as strongly as the hindsight list that asks for 20. The sentence in milestone 20, that the list with hindsight goes with future movement about one and a half times as strongly as the best honest list, is withdrawn. It was true of the two honest lists in the example and it was not true of the honest lists anyone would write.

The interval says something about milestone 20 on its own terms too. Its gap of +0.026, against the honest list at the same test, runs from -0.003 to +0.057. So even against the strict baseline it could not be told from zero on this day.

Why the gap closes is one line of the output. The whole-day list at 20 names, on average, 42.5 stocks a minute before they have been active. Of those, 40.2 are already on the honest list of stocks active so far at 5 seconds. That is 94.6 in 100. What the hindsight list seemed to know about them was that they trade, and a looser test knows that without waiting for the close.

The number behind the lists, in how many of the last 600 seconds a stock traded, has a correlation of +0.020. That is below all twelve lists. A correlation measures a straight line, and the lists say that what goes with movement is whether a stock trades at all, far more than how much. That reading is a guess from this table and was not tested.

The four groups at each test, as stocks in the group and the share whose price moves in the next five minutes:

| Test | Active now | Active earlier, not now | On the list, not active yet | Never active that day |
| --- | --- | --- | --- | --- |
| 5 seconds | 85.6, 89.7% | 61.2, 48.4% | 20.4, 29.0% | 27.0, 8.3% |
| 10 seconds | 56.4, 94.3% | 56.3, 68.8% | 29.1, 49.3% | 52.4, 15.7% |
| 15 seconds | 39.3, 95.7% | 48.3, 76.9% | 31.4, 72.1% | 75.2, 22.8% |
| 20 seconds | 29.2, 96.3% | 39.3, 78.5% | 42.5, 78.3% | 83.2, 26.8% |

The last row is the table of milestone 20, now reached by two routes. At every test the stocks in the third column move more often than those in the fourth. So a whole-day list does name stocks that are about to move, at any one test. That is what the fifth column of the first table measures: held to the same test, the whole-day list is ahead of the honest one by 0.023 to 0.033, at all four tests. Two of those four intervals reach zero and two clear it by a little, and the four are made from the same stocks, so they are not four separate findings.

## What changed after the run

Four things, none of which moved a number that was already printed.

One comparison was added. The gap fixed beforehand lets the honest side choose among eight lists and holds the whole-day list to one test. The even-handed version lets both sides choose: the best whole-day list, which is the one at 10 seconds with +0.123, minus the best honest list. That is +0.031, and with the stocks drawn again and both choices made again in each draw it runs from +0.006 to +0.052. It was added because the first table showed it, which is the wrong reason to add a comparison, and it is the most favourable of the ones looked at. It is reported for that reason with this label on it and is not the result.

One line was added to say why the gap closes: the 40.2 of 42.5 above. It was worked out after the first run.

Two checks were added on the drawing of stocks, since nothing looked at it. Each stock has to come up about 2,000 times in all, within six standard deviations. And for the first 25 draws every correlation is worked out the long way, from the cells of the stocks drawn with their repeats, and has to equal the one from the sums to twelve decimal places.

Handling of a missing return was taken out and replaced by a refusal. Both scripts had code to set aside a stock that has a price and no return five minutes later. Two planted bugs in that code were missed, because on this day no such cell exists: every stock with a price at a minute measured has one five minutes on. Code that no data reaches cannot be checked, so the scripts now refuse a day that has such a cell, and say so. Each run sets the refusal off on purpose, by blanking every price of one stock that is never on a list, and requires the day to be refused for that reason and no other.

## How it was checked

The lists. At every test, all three lists equal a second count on one wide table at every second for every stock, as at milestone 20. The second count takes the test as a number, so a list compiled at the wrong test is caught.

The second route. `by_stock` in `scripts/fair_baseline.py` works out which minutes are measured, which stocks have a price, the three lists, the count of seconds traded and the size of the next return, one stock at a time with `numpy.searchsorted` on the exported rows. It agreed with the compiled program at every cell on its first run: membership exactly, and the returns bit for bit. The table of four groups, summed one stock at a time, agrees to twelve decimal places at every test.

Agreement on a first run proves little by itself, so the check was made to fail. 17 bugs were planted in the two scripts: in the first route, in the second route, in the step that compiles a looser test, in the sums behind the correlations, and in the drawing of stocks. All 17 are caught. On the first trial it was 14 of 16, and the two missed are the ones that led to the refusal above.

Three faults were also put into the compiled side by hand, in a copy. Making `asof` read the next row is caught by the count of the lists. Making the label look four minutes ahead, and making it forget to take one away, are caught only by the second route, since the count of the lists never looks at a return. Before this milestone no check compared this program's label with anything.

The correlations are computed from six sums for each stock, so that drawing the stocks again is a matter of adding sums up. For all thirteen columns the result equals `numpy.corrcoef` on the cells themselves to twelve decimal places.

`scripts/fair_baseline.py` prints the same text on pandas 3.0.5 with numpy 2.5.3 and on pandas 2.3.3 with numpy 2.2.6. One run takes about 40 seconds and a little over 1 GB.

What has one route only: which lists count as honest, which is a definition, and the lines that take percentiles and print.

The compiler, the runtime, the reference interpreters and the other checks were not touched. The 375 planted bugs of milestone 20 were caught in one run then and were not run again. The 17 new ones were run on their own, through the same runner.

## How far to trust it

One day and 200 stocks, as before, and the 200 were chosen with hindsight. The size of a move and not its direction. Not a profit.

The intervals are probably too narrow. Drawing stocks again treats them as separate, and on one day they are not: when the whole market moves, they move together. Nothing here allows for that.

The plan was written before the run and is above as it was written. The changes made afterwards are listed and labelled.

## What can be said now

The checker refuses a list of stocks made from the whole sample, because the list cannot be computed at the time it is used. That holds whatever the list scores.

On this day the list named about 42 stocks a minute before they had been active, and those stocks did move more often than the ones that never were. But an honest filter with a looser test already held 40 of the 42, and went with future movement at least as strongly. Fixed in advance, the comparison showed no advantage for hindsight.

Held to the same test, the whole-day list was ahead by 0.02 to 0.03 at each of four tests. That is one day, it is about the size of what loosening the test gives for nothing, and half of those intervals reach zero.

Cannot say: that the whole-day list knew more than an honest list, or "+0.084 against +0.058" as a finding. Cannot say the +0.031 without saying it was chosen after the numbers were seen.

Can say: the number was tested against a fairer baseline that was written down first, it did not hold, and it was withdrawn.
