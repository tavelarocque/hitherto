# 57. Proving the operators

The Lean proof in `proofs/HithertoSoundness.lean` shows that a program with a lag of zero or less cannot see the future, provided each operator looks only as far as its rule says. Until now that condition was an assumption for `asof`, the windows, `bar` and the expanding operators, written `CausalAsof` and `ReachBounded`. The runtimes were tested against it, not proved to meet it.

This page is about proving it for the algorithms of the Rust runtime. The C++20 one was written operator by operator alongside it, and pandas, Polars, OCaml and the Python streaming backend go about it differently. They are tested, as before.

## Backward `asof`

The Rust runtime keeps one position in `b` and never goes back. For each tick of the clock it moves past the rows stamped at or before that tick, and hands over the value it passed last. In Lean that is `drain`, the inner loop, and `asofLoop`, the outer one.

What it should compute is said without a loop. `latest t b` takes the rows stamped at or before `t` and returns the value of the last one, or nothing. `asofLoop_correct` proves the two equal at every tick, provided the clock and the rows are in time order. Equal stamps are allowed, and the later row wins.

Only rows at or before `t` appear in `latest t b`, so rows after `t` cannot change it (`latest_causal`). That gives `causal_semAsof`, which is the condition the soundness proof had assumed, and `sound_semAsof` states the soundness rule with the assumption gone.

The two conditions on order are needed, and Lean can show what happens without them:

- With the clock out of order the loop reads the future. On the clock 5, 1 with one row stamped 5, the tick at 1 is given that row (`unsorted_clock_leaks`).
- With the rows out of order it loses data. It stops at the first row that is too late and never sees an earlier one behind it (`unsorted_rows_go_missing`).

The first of these was a fault in the runtimes and not only a remark about the model. The pandas and Polars backends refuse an input whose stamps are not strictly increasing. The Rust and C++20 batch programs took one. The compiled Rust `asof`, given the clock 5, 1 and one row stamped 5, returned that row at 1. Nothing in the type system can see this, since the order of the rows is a fact about the data.

Every generated Rust and C++20 `run` now checks its inputs first: strictly increasing stamps, stamps on the declared bar grid, and as many values as stamps. Rust panics and C++20 throws `std::invalid_argument`, each naming the input. The live engines already refused a row that came too late. `scripts/check_input_order.py` hands the same inputs to pandas, Rust and C++20, 3 good and 9 bad, and there are eleven new planted bugs, all caught. A `Bitemporal` may come in any order, since `as_of` sorts it, and is held to its grid and to columns of one length. Code generated from now on calls these checks, so it needs the `hto_rt.rs` or `hto_rt.hpp` that came with the same compiler.

## A contract for `asof` in Rattle

[Rattle](https://github.com/anthropics/rattle) is a language like Rust in which a function carries a contract, and the compiler wants a proof that the machine code keeps it. That would close the gap this page leaves open, between a model of a loop and the loop. `proofs/rattle/` holds a draft for backward `asof`:

- `src/lib.rt` is the loop with its contract: given a clock and stamps in order, and as many values as stamps, the result is `specs.asof` of them.
- `specs/Lib.antt` says what that is, by recursion on the rows. `latest_cons` in the Lean file proves that Lean's `latest` obeys the same recursion.
- `Loop.antt` proves, for the loop written again as a function on lists, that it computes `specs.asof` (`loop-correct`), and that a tick at or before `T` reads the same from the rows known by `T` (`latest-known`). A contract speaks of one run, and no look-ahead compares two, so the contract asks for more: the exact answer, from which the second statement follows.

What has been checked, and what has not. AnTT, the proof checker that Rattle uses, accepts the specification and both theorems (`scripts/check_antt.py`), and the proofs no longer check when the loop compares the wrong way round, when the contract asks for the first row, or when the clock need not be in order. No Rattle compiler has read `src/lib.rt`. Nothing ties `loop` to it but a reading of the two side by side. Rattle's documents ask for 16 GB of memory to run it and 32 GB to build it, which was more than was at hand. It is also a research preview that its authors say has known holes. So this is a second proof about a model, in the checker that a proof about the machine code would use, and not that proof.

The draft has stamps as `u64` where the runtime has `i64`, and a value it never looks into where the runtime has a double.

## `rolling`

A window is two positions in the rows, `left` and `right`, that only move forward. What Lean models is which rows lie between them. What is done with those rows is any function at all, called `agg`, so floating point never enters.

- **Trailing.** `trailLoop_correct`: when stamps strictly increase, the row at `t` gets the rows in `(t - w, t]` and no others. So a trailing window keeps its input's lag (`sound_trailing`).
- **Centred.** `centreLoop_correct`: the row at `t` gets the rows in `(t - lo, t + hi]`, where `hi` is half the width rounded down. The checker adds half rounded up, which is the same or one nanosecond more, so it is on the safe side (`sound_centred`).
- **Centred on a bar grid.** There the checker adds less: only the whole bars that fit in half the width. `reach_semRollingBar` proves that is enough, because between bars there are no rows to see.

Trailing sum, mean and std do not go through this loop. They are added up in blocks, by `rolling_own_rows`, and that is tested and not modelled.

## The queue of trailing `min` and `max`

Looking through a whole window at every row would be slow, so the runtime keeps a queue. A new value first removes from the back every value it makes useless: for `min`, those at or above it, which can never be the smallest again while it is there. Then it joins at the back. Rows that leave the window leave from the front. The answer is read off the front.

`queueLoop_correct` proves that the front of the queue at `t` is `least` of the window `(t - w, t]`, and `least_spec` and `least_eq_none` say what that is: a value of the window that no other value of the window comes before, or missing when no row in it has a value. The proof carries one fact from row to row: the queue holds exactly the rows that come before every later row in the order (`leaders`).

`min` and `max` are one proof, with the order turned round. Only comparisons are used, so it covers doubles, with a NaN as a missing value. It does not tell 0.0 from -0.0. The least count that `rolling` can be asked for is not in the model.

## `bar`

Two things are modelled: which rows a bar holds, and which bars exist.

- **Which rows.** `barLoop_correct`: the bar that ends at `e` holds the rows in `(e - w, e]` and no others.
- **Which bars.** `barLoop_ends`: there is a bar at every multiple of the width from the one that holds the first row to the one that holds `stop`, empty or not. `stop` is the moment worked out from the end of the whole sample.
- **The reach.** A bar stamped at its end keeps its input's lag (`sound_bar`), and one stamped at its start adds its width (`sound_bar_start`). As before, what is done with the rows of a bar is any function.

`stop` is the same in both samples, by assumption, as it is in the changed-future test. docs/53 found what happens when it is not: bars used to run to each stream's own last row, so an empty bar told that the stream would trade again. That rule is here too, as `semBarOwnEnd`, and `own_end_leaks` proves that it reads the future: two streams agree up to 5, only one has another row at 9, and only that one has a bar at 4. Trying to prove the old rule sound would have failed at this step.

`shift` and `lead` needed nothing new. The soundness proof already defines them as moving a stream's stamps and proves their reach.

## Expanding `zscore` and `minmax`, and `ewm`

These go once through the rows with a few numbers in hand, change them at every row and work the answer out from them. `scanLoop_correct` says it for any such loop: the answer at `t` comes from the rows stamped at or before `t`, taken in order, and from nothing else. The body of the loop may be any function, so the theorem holds for the floating point it does, digit for digit. The three bodies are written out in Lean as well (`zStep`, `mStep`, `eStep` and what goes with them), so that they can be run against the Rust. That their arithmetic is a good z-score is not proved. That it does not look ahead is.

## `paired`

`paired` puts two series side by side and then takes a window over the pairs. The windows are the two of `rolling`. The new part is the join, `align_outer`, a merge that keeps every stamp of either side. `alignLoop_correct` proves that it gives a row wherever either series has one, holding both values, with a missing value for a side that has none. So `paired` is known once both its inputs are, and a centred window adds what lies ahead (`sound_paired`). The sums it takes over a window are made in blocks, as those of `rolling` are, and are not modelled.

## `across`, `top` and `present`

These compare symbols with one another at one moment. The runtime goes through the moments at which any symbol has a row, and keeps one position in the rows of each symbol, and one in the bars at which it is a member. `seekLoop` is that walk for one symbol, and `seekLoop_correct` proves that at each moment it reads the row stamped then and no other. What is made of the values read, a mean, a rank or the choice of the highest, is any function of them. So a value of `across` at `t` depends on the panel and the universe at `t` alone, and the conditions the older panel theorems took are proved (`pointwise_acrossStream`, `pointwise_acrossPanel`, `pointwise_choose`). How the list of moments is made, a sort that drops repeats, is not modelled.

## `as_of`, and a leak the compiler accepted

`as_of(clock, b)` reads, at each stamp `t` of the clock, the revisions of `b` published by `t`. The checker gave the result the lag of the clock. That is right for a clock with a lag of zero or more and wrong for one that was moved later:

```
input c   : Stream[event, lag 0ms]
input gdp : Bitemporal[event]
feature f = lead(as_of(shift(c, 5s), gdp), 5s)
```

`shift(c, 5s)` has a lag of -5s: its row at `t` was known five seconds before. The revisions read at `t` were not. They are known at `t`. The checker took -5s for the pair, the `lead` brought it to zero, and `f` was a feature. With a revision published at 12 s, `f` changed from 7 s on.

The lag is now the later of the clock's and zero, and the program is refused, with the `lead` as the cause. `sound_semAsOf` proves the new rule, and `as_of_clock_lag_leaks` that the old one is wrong. The leak was found by trying to put `as_of` under the theorem of the next section, which asks what the checker claims and not only what a sensible program does. The older Lean theorem for `as_of` was true, and did not say this: it was about a clock with a lag of zero or less and moments up to `T`, and never about the lag that the result is given. `scripts/check_bitemporal.py` has the program, for a stream and a panel, and there is a planted bug that brings the old rule back.

The loop is modelled too. It lets revisions in as the clock reaches them, keeps the last value published about each moment, and reads the latest moment at or before the tick. `asOfLoop_correct`, `learned` and `strict_learned` say so. The sort that puts revisions in order of publishing first is not modelled.

## Random programs over everything, and a second leak

Both leaks so far were in parts of the language that no random test reached. `scripts/diff_emit.py` draws random programs that both compilers take, and the OCaml compiler has no `Bitemporal`, `as_of`, `where`, `clip`, comparison, `ewm` or function. `scripts/check_random_leaks.py` draws from everything the Python compiler takes, with lags above and below zero on the inputs and a `shift` or a `lead` at any place. Each output is held to the lag the checker gave it, on data that agree up to a cut and differ after it.

The fifth program it wrote found another leak, in the runtimes this time and not in the type system. `where` and `clip` with a stream beside a panel gave every symbol the stream's rows from the first one on, also from before the symbol had any row of its own. In this program a stock that first trades at 4 s changed the count at 1 s from 1 to 2:

```
input a : Stream[bar 1s, lag 0s]
input p : Panel[bar 1s, lag 0s]
let w = where(1, a, p)
feature n = across(w, present(w), count)
```

That is survivorship bias, in a program accepted as a feature. `a + p` had always cut the stream to start at the symbol's first row, and `where` and `clip` now do the same in pandas, Polars, Rust and C++20. The live engines and OCaml refuse such a mix, so they had nothing to fix. `check_native_operators.py` had compared 272 mixes across the backends and passed, because every backend was wrong in the same way and a comparison cannot see that. One of its stocks now lists half way through.

Two faults that were not leaks came up as well. `ewm(..., std)` stopped with a division by zero in the Python runtimes when a gap was so long against the halflife that every weight had gone to zero; Rust and C++20 already gave a missing value there. And a bar over `latest_revision` could stop with an error, or not compile for a panel, when a revision was about a moment after the last row of the sample. Such bars now run to the last event time.

With those fixed, 3,000 programs under seeds 1 and 2 showed no more, on 6,802,014 output rows. To see that the test can find a leak, nine lag rules in the checker were weakened one at a time: the centred windows, the start-stamped bar, `asof` in both directions, the full-sample scales, `latest_revision`, comparisons and `where`. It caught all nine. A random test finds what it happens to draw, so this is evidence and not a proof.

## The same programs compiled

`scripts/check_random_native.py` puts 40 of the random programs into one, compiles it to Rust and to C++20, and holds every output to pandas. On 3,643 outputs of 1,040 programs, three samples each, both languages gave the same 6,902,141 rows as pandas. No operator was at fault. 34 series that put an infinite value into a window were left out where they differ, since pandas' windows pass over infinities and the native ones do not (docs/19), and 1,222 values because they rest on the last digit. One thing did come up: generated C++20 did not build with `-Wall -Wextra -Werror` if the program declared an input it never used. A batch is no substitute for the programs written by hand: of four Rust faults planted under this check alone it caught one, and the other three are caught there.

## The same programs live

A live engine is given one row at a time, so it cannot read a row it has not been given. It can let a row out too soon and be wrong. `scripts/check_random_live.py` takes each feature of the random programs that the Python streaming backend accepts, feeds it row by row in time order, and compares everything that came out with pandas. Three faults turned up:

- `fill` and `asof` of a stream from a panel gave each symbol the stream's rows from before the symbol's first own row, the same fault as in `where` above. All four live generators, Python, C++20, Rust and OCaml, had it, and the checks between them could not see it. pandas and the batch programs were right.
- A centred window with an even width held one row too many, the one at its left edge, in the Python streaming backend. The compiled engines have no centred windows live.
- A feature built on a `label`, such as a `lead` that is shifted back, compiled in the Python streaming backend and then stopped with a `NameError`.

With those fixed, 3,188 features of 3,000 programs under seeds 1 and 2, each on two samples, gave the same 3,757,205 rows as pandas, at least 97% of them before the sample was over. Seven values were not compared, since they rest on the last digit, and two features had an infinite value on the way. 1,634 features use something the engine does not do and were refused with a message. The OCaml engine is checked by hand-written programs and not these: `check_ocaml_live.py` now fills and clocks a stream from a panel with stocks that list after the stream has stopped, and all 12,460 rows of that program are as in pandas, out at the same push as in the Python engine.

## Whole programs

The soundness theorem took operators as functions that come with a proof of their reach. `Prog` is a program built only from the operators above, over streams, panels and universes, where an operator on streams works on a panel symbol by symbol. `program_noninterference` is the theorem for a feature that is a stream and `panel_noninterference` for one that is a panel: if the lag the checker works out is zero or less, two samples that agree on what is known by `T` give the same output at every moment up to `T`. No condition on an operator is left among their hypotheses. What is left:

- Both samples have the same end, which `bar` needs.
- Inputs keep their declared lag, which no compiler can see.
- `run` is given one list of stamps, `grid`, for both samples. Any list will do for the theorem, but only one that is in order and holds every stamp of both samples, moved by the shifts of the program too, makes `run` the program that was meant.
- `lagOf` is the checker's rules written again in Lean. The checkers themselves, in OCaml and Python, are not proved to follow it. `scripts/check_lean_lags.py` takes the random programs of the last section, writes each output as a `Prog`, and has Lean build it and work out `lagOf`. The Python checker gave the same lag to all 11,182 outputs of 3,000 programs, and seven rules changed in the checker one at a time were each noticed. The OCaml checker is held to the Python one by `scripts/diff_check.py`, for what it knows.

On a bar grid a centred window has the smaller reach the checker gives it, the whole bars that fit in half of it (`centredBar` and `pairedCentredBar`). `where` and `clip` of three series are not one operator in `Prog`, only one two-sided operator after another. What is done with values is any function throughout, so nothing is said about rounding.

## Which symbols there are

Those two theorems run both samples on one list of symbols. A real run knows the symbols it is handed, and a stock that lists after `T` is in one sample and not in the other. The leak in `where` and `clip` lay in just that gap, so no proof under that assumption could have found it.

The assumption is gone. In Lean a stream beside a panel is now cut to start at the symbol's own first row (`semSince`, which is `_since` in the runtimes), and an operator gives no row where none of its inputs has one. With that:

- A symbol with no rows in any input has none in any panel the program makes (`run_silent`), and leaving such symbols off the list changes nothing (`run_filter`).
- So the main theorem holds for two samples each run on its own symbols (`noninterference_any_symbols`).
- A symbol of which nothing is known by `T` has no row in a feature up to `T` (`unlisted_symbol_is_silent`). A stock nobody has heard of yet shows nothing.

`uncut_stream_shows_a_later_symbol` is the old behaviour of `where` and `clip`: two samples that agree up to 3, where a count at 1 is 1 in one and 2 in the other. The cut itself is a definition in Lean that says what the runtimes do. That they do it is tested, by `check_random_leaks.py` and by the planted bugs that take it out.

## Are the models the same loops?

A slip in copying a loop into Lean would leave a true theorem about the wrong program. `scripts/check_lean_model.py` takes the definitions out of the proof file, runs them with `lean --run`, and runs `runtime/hto_rt.rs` on the same random cases, 4,000 for each of the thirteen kinds. They agree on all of them. Half the cases have their stamps in order (all of them outside `asof` and the two windows), and there both also match a third version written in Python from the statement of the theorem, except for `zscore`, `minmax` and `ewm`, where Lean and Rust are held to each other to the last bit. The others are out of order, where the theorems say nothing, and the loops still agree, including where both versions of `asof` read the future. In a window or a bar the value of row `i` is `2^i`, so that a total says exactly which rows were in it. For stamps in order the trailing sums that are added up in blocks are held to the same totals. Bugs put into the Rust loops and into the models are each reported.

That is a test, on the cases it draws, while the proofs cover all inputs in order. Together they say the Rust loops very likely compute what was proved, and not that they are proved to.

The proofs are about models of the loops. Nothing in them reads the Rust, and a fault in the Rust compiler is outside them too.
