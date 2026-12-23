# 57. Proving the operators

The Lean proof in `proofs/HithertoSoundness.lean` shows that a program with a lag of zero or less cannot see the future, provided each operator looks only as far as its rule says. For `asof` and the windowed operators that condition is an assumption, written `CausalAsof` and `ReachBounded`. The runtimes are tested against it, not proved to meet it.

This page is about proving it for the algorithms the runtimes use.

## Backward `asof`

The Rust runtime keeps one position in `b` and never goes back. For each tick of the clock it moves past the rows stamped at or before that tick, and hands over the value it passed last. In Lean that is `drain`, the inner loop, and `asofLoop`, the outer one.

What it should compute is said without a loop. `latest t b` takes the rows stamped at or before `t` and returns the value of the last one, or nothing. `asofLoop_correct` proves the two equal at every tick, provided the clock and the rows are in time order. Equal stamps are allowed, and the later row wins.

Only rows at or before `t` appear in `latest t b`, so rows after `t` cannot change it (`latest_causal`). That gives `causal_semAsof`, which is the condition the soundness proof had assumed, and `sound_semAsof` states the soundness rule with the assumption gone.

The two conditions on order are needed, and Lean can show what happens without them:

- With the clock out of order the loop reads the future. On the clock 5, 1 with one row stamped 5, the tick at 1 is given that row (`unsorted_clock_leaks`).
- With the rows out of order it loses data. It stops at the first row that is too late and never sees an earlier one behind it (`unsorted_rows_go_missing`).

The first of these was a fault in the runtimes and not only a remark about the model. The pandas and Polars backends refuse an input whose stamps are not strictly increasing. The Rust and C++20 batch programs took one. The compiled Rust `asof`, given the clock 5, 1 and one row stamped 5, returned that row at 1. Nothing in the type system can see this, since the order of the rows is a fact about the data.

Every generated Rust and C++20 `run` now checks its inputs first: strictly increasing stamps, stamps on the declared bar grid, and as many values as stamps. Rust panics and C++20 throws `std::invalid_argument`, each naming the input. The live engines already refused a row that came too late. `scripts/check_input_order.py` hands the same inputs to pandas, Rust and C++20, 3 good and 8 bad, and there are nine new planted bugs, all caught. A `Bitemporal` input is not checked here.

## Is the model the same loop?

A slip in copying the loop into Lean would leave a true theorem about the wrong program. `scripts/check_lean_model.py` takes the definitions out of the proof file, runs them with `lean --run`, and runs `runtime/hto_rt.rs` on the same random cases. The two agree on 4,000 cases. Half have their stamps in order, and there both also match a third version written in Python from the statement of the theorem. The other half are out of order, where the theorem says nothing, and the two loops still agree, including in the 802 cases where both read the future. Three bugs put into the Rust loop and two put into the model are each reported.

That is a test, on the cases it draws, and the proof covers all of them. Together they say the Rust loop very likely computes `latest`, and not that it is proved to.

This is a proof about a model of the loop. Nothing here reads the Rust, so a slip in copying the loop into Lean, or a fault in the Rust compiler, is outside it.
