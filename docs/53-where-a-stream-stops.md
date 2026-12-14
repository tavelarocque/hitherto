# 53. Where a stream stops

Since day 11 the changed-future test has kept two things the same in its two samples: the moment the sample as a whole ends, and the moment each single stream ends. The README listed both as limits. docs/19 took the second away for panels, whose bars run to a moment worked out from the end of the sample, the reach, and not to any stock's own last row. A plain stream kept its old rule, bars from its first row to its own last, and docs/19 and docs/21 both left the question of changing it "for later", because the change would move numbers written down since day 11.

This milestone set out to look at that limit and found that it hid a leak.

## The leak

```
input s : Stream[event, lag 0ms]
input c : Stream[event, lag 0ms]
let n = bar(s, 1s, count)
feature f = asof(c, n)
```

`c` ticks once a second. `s` trades at 0.5 s and 1.5 s. On one day it trades again at 9.5 s; on the other it never does. Up to a cut at 5 s the two days are the same row for row.

| `f` at | `s` trades again | `s` stops |
| --- | ---: | ---: |
| 3 s | 0 | 1 |
| 4 s | 0 | 1 |
| 5 s | 0 | 1 |

On the first day `s` has bars at every second up to 10 s, and those at 3, 4 and 5 s are empty, with a count of 0. On the second its bars stop at 2 s, its own last row, so there is no bar at 3 s and `asof` falls back to the count at 2 s. A feature with lag zero says 0 or 1 at 3 s according to whether `s` will trade later in the day. The compiler accepted it.

The live engine matched pandas only by waiting. Fed the second day one row at a time, it let the row for 3 s out at the flush, at the end of the data; fed the first, it let it out when `s` traded at 9.5 s. A feature that cannot be given until an unknown later moment is what this language exists to refuse.

## Why day 11 let it through

docs/11 found the effect on the day the test was first run, in a program that did nothing but make bars: empty bars appeared or not before the cut according to where the data ended. It treated this as "an effect of where the sample stops and not a look-ahead leak", on the grounds that whether a bar row exists "carries no information inside the sample", and it held each input's end fixed from then on.

That is true of one stream read alone. It is not true once a second stream reads it. `asof`, `fill` and arithmetic all pair the rows of two series, and what they give at a moment depends on which rows the other one has there. An empty bar that exists only because the stream trades again is then news of the future, in a value.

## The rule

Every bar now runs to the reach of what it bars, a stream's as well as a panel's. The reach is worked out from the program and the end of the sample with the table of docs/19: the end of the sample for an input, moved by a shift or a lead, rounded up to the bar for a bar, the later of two for arithmetic. Where a stream's rows stop is never seen in its bars.

The end of the sample is still taken as known, and still held fixed by the test. It is one moment for the whole run, and live it is simply now.

One consequence worth knowing: if `flow` stops trading at 15:00 and `mid` runs to 16:00, the bars of `flow` run to 16:00, empty for the last hour.

## Every backend

The rule is in every place that lays out bars, and each was checked against pandas:

- both compilers, OCaml and Python, and the reference interpreter they are tested against;
- Polars;
- the live Python engine, whose bars run on through quiet time once time has passed and, at the flush, to the reach, moved by any shift on the way;
- Rust, C++20 and OCaml Incremental, batch and live. These are built from an IR that knew nothing of reaches: it marked series that came from a panel and ran their bars to the end of the sample itself. The IR now works out each reach the way the generators do (`ir.reach_of`), and each backend writes it out. That fixed an older difference as well. Before, Rust and C++ ran `bar(shift(mid, 2s), 1s, count)` over a panel to the end of the sample and not 2 s past it, two bars short of pandas for every stock. No program in any check had a bar of a shifted panel. One does now;
- the C++ engine for programs of streams only, which the raw ITCH day of docs/52 drives. Its bars stopped at each stream's own last row at the flush; it now tracks the latest row pushed and runs them to the reach.

With every stream's bars under the same rule, whether a series came from a panel no longer decides anything. That flag, and the function that worked it out in each compiler, the reference and the IR, are gone.

## The test

`scripts/diff_emit.py` no longer keeps each stream's end. A stream may now stop at the cut, or run on to the end of the sample where before it stopped early. Only the end of the sample is held. Run against the old rule, the random half of the test fails on `examples/pipeline_enough.hto`: rows of `imbalance` at or before the cut exist only when `flow` trades again. On the new rule all 500 stream programs and 225 panel programs of seed 0 pass.

A program written for the leak went in with them:

```
input s : Stream[event, lag 0ms]
input c : Stream[event, lag 0ms]
input g : Stream[bar 1s, lag 0ms]
feature stale = asof(c, bar(s, 1s, count))
feature filled = fill(asof(g, bar(s, 1s, sum)), 0)
feature moved = asof(c, bar(shift(s, 2s), 1s, count))
feature gone = asof(c, shift(bar(lead(s, 3s), 1s, count), 3s))
feature both = bar(s, 1s, count) + bar(c, 1s, count)
label ahead = asof(c, bar(lead(s, 5s), 1s, count))
```

On random data it did not catch the old rule, five data sets out of five. The leak needs a whole bar with no row of `s` in it between its last row and the cut, and the test's data crowds rows around the cut on purpose, a millisecond apart and a second apart, because that is where most leaks show. A crowd leaves no empty bar. So the program also runs on two days written by hand, in `check_a_stream_that_stops`: the same up to the cut at 10 seconds, with `s` stopping at 6.5 seconds on one and trading again at 12.5 on the other. On the old rule `stale`, `filled`, `gone` and `both` all differ before the cut. On the new rule none does, `stale` reads an empty bar at 8.25 and 9.25 seconds, and the label, which reads five seconds ahead, differs, so the check is not blind. On random data the program still holds the two compilers to each other.

The live checks gained five features, and later two more, in the program that `scripts/check_cpp_live.py`, `check_rust_live.py`, `check_ocaml_live.py`, `check_late_rows.py` and `check_native_operators.py` share. In it `index` stops after ten seconds while the panels run on:

```
feature idx_stale = asof(mkt_mean, bar(index, 1s, count))
feature idx_moved = bar(shift(index, 2s), 1s, count)
feature idx_early = shift(bar(lead(index, 3s), 1s, count), 3s)
feature idx_twice = bar(shift(bar(index, 1s, sum, at_start), 1s), 5s, count)
feature idx_both  = bar(index + shift(index, 1s), 2s, count)
```

The first is the leak above; the others move the reach, round it, or take the later of two. In C++, Rust and OCaml live they match pandas, and the Python engine push for push, in time order and with late rows.

## A row let out a push late

The rule took away something the live checks had leaned on. A stream's bars used to stop vouching for time at the stream's last row, so after ten seconds `bar(index, 1s, last)` held back everything that read it, for the rest of the day. Several watermark rules were tested only through that hold: a pair or an `asof` must wait for the slower of its inputs, and a stock with no watermark yet holds a panel back. Once every bar ran on, the two inputs of each of those moved together, and nine planted bugs in that code went unseen.

Two more features in the same program make one input trail the other again:

```
feature wm_new_symbol = across(p_end + shift(asof(p_end, bar(index, 5s, last, at_start)), 5s), u_now, demean)
feature wm_trailing   = shift(asof(mkt_mean, bar(index, 5s, last, at_start)), 5s) + mkt_mean
```

The bar stamped at its start trails the clock by five seconds, and the shift around the `asof`, not around the bar, keeps that inside the program. `wm_trailing` catches an `asof` that passes on the larger of its inputs' watermarks.

`wm_new_symbol` found a bug, in the Python engine, the reference that the other live engines are held to. In a pair of two panels, a stock that first shows up on one side started the other side with no watermark, and held the whole pair back until that side's watermark moved again. A panel's watermark holds for the stocks it has not seen yet, so the new stock can start from it, and C++, Rust and OCaml did. On the invented day AMD's first bar came at 4 seconds, in the same push that had already moved the other side past 4.118 seconds, and the Python engine let the 4-second rows of the `across` out one push after the others. The old rule hid it, because the stopped stream held the pair back far longer. The Python engine now starts a new stock's panel side at that panel's watermark. `check_native_operators.py` also has the bar of a shifted panel and of a lead of a stream stamped at its start; both are identical to pandas to the last bit in Rust and C++.

## Rows on time

Fed one row at a time, the live engine now lets the row for 3 s out at the next row in time, at 4 s, on both days. Before, it waited for `s` to trade again or for the data to end.

`advance(t)`, which tells a live engine that time has passed to `t`, now runs a stream's bars on to `t`, as it already did a panel's: the bars up to `t` are known to be empty. `scripts/check_stream_backend.py` had counted ten bars of flow after an `advance` to 11 s with the last row at 9.3 s. It is eleven now, and ten without the `advance`, as in pandas.

## What moved in the numbers

On the real days in pandas, nothing. On the three single-stock days the hand-written versions and every output kept their row counts: for AAPL, CROX and TRNX the last execution of the day gives both a mid and a flow, so the two streams end in the same second. `scripts/pipeline_by_hand.py` now lays out each stream's seconds to the second that holds the last row of either input, which it had not needed to. On the 200-stock days the stocks are a panel, whose bars already ran to the end of the sample.

The bridge of docs/52 moved. It runs one engine per symbol, and there each symbol's mid and flow are plain streams. A stock's flow counts only executions against displayed orders, and its mid hidden ones as well, so when its last trade of the day is hidden, its mid outlasts its flow. That happens on 243 of the 1,601 exported symbol-days, and never the other way. The bars of flow, and the features read from them, now run on to the second of the last mid. Every count of input rows is as before: 86,057,952 pushed, and 3,563,545 identical to the exports. The feature rows:

| | Before | Now | |
| --- | ---: | ---: | ---: |
| Every symbol, eight days | 2,225,303,136 | 2,252,436,417 | +1.2% |
| Exported symbols, identical to pandas | 68,431,388 | 68,939,424 | +0.7% |
| The invented day | 19,796 | 19,799 | +3 |

Each day gained between 1.0% and 1.4%. All 1,609 exported symbol-days and the invented day still match pandas, which now gives the new rows too. The times in docs/52 were not measured again: this run shared the machine with the rest of the tests.

## Planted bugs

Fifteen new ones: one in each place the rule now lives, in both compilers, the reference, the IR's reach of a shift, the reach arithmetic of Rust, C++ and OCaml, the C++ stream engine's flush and what it is told, the live bars of Rust, OCaml and Python, and Polars, and one for the Python engine's new stock in a pair. Nine old ones broke the flag for streams made from a panel, which is gone. Four had to be pointed at lines that moved.

Run on their own, the new ones and the four that moved were all caught except three, and none of those three was a hole in the tests:

- The OCaml bug was first planted in the line that makes a panel's bars, where every operand is a panel, so it changed nothing. It now sits in the line that makes a stream's bars, and the OCaml checks catch it.
- The IR's bug was given only the checks every file gets, and none of those reads the IR. `hitherto/ir.py` now gets the Rust, C++ and OCaml checks, and the Rust native-operator check catches it on `bar(shift(mid, 2s), 1s, count)`.
- A bug that let the hand-written seconds stop at each stream's own last row could not be caught, because on AAPL, CROX and TRNX both streams end in the same second, so the line changes no number. It was taken off rather than kept as a bug that no check can see.

The first full run then missed nine old ones, all in live watermarks, as above. One, the `asof` that passes on the larger watermark, is caught again by `wm_trailing`. The bug for the Python engine's new stock was missed at first too: the checks a Python engine file gets hold it to pandas, which says nothing about when a row comes out. Its files now also get the C++ live check, which holds it to C++ push for push. The other eight were taken off the list, because no program can show them now:

- Five were in the branch for a bar that does not run on through quiet time, in Rust, C++ and OCaml. A live engine takes that branch only for a bar of something with no reach, and the only such thing is a bitemporal input, which the live engines refuse. The branch stays, unused.
- Three let a stock with no watermark yet go by, in a pair in Rust, C++ and OCaml. Every bar now vouches for time from the first push, so a stock in a pair has a watermark as soon as the panel does, and the check is never reached with one missing.

That makes 711. On a full run, `planted_bugs.py --jobs 8` with the real days at hand, all 711 ran and all 711 were caught.

## Limits

The end of the sample is taken as known, and the changed-future test holds it fixed. A leak that worked only through that moment would not be seen. It is one moment for every stock and every stream, and live it is now.

Programs whose streams end at very different moments now have more rows: bars of a quiet stream run to the end of the sample. That is the price of not knowing, at 3 s, whether a stream has stopped for good.

The argument that rows do not leak is still on paper, now with one more case in it that the first draft got wrong.

## Version 0.13.0

Version 0.13.0 covers this and docs/51 and 52: every bar runs to the reach of what it bars in both compilers and all six backends, so a program whose streams end at different moments gets more rows than under 0.12.0; the fix to the Python live engine's panel pairs; `check_a_stream_that_stops`; the eight real days; the raw ITCH day live and the invented one; and 711 planted bugs.
