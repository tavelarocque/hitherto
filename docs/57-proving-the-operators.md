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

This is a proof about a model of the loop. Nothing here reads the Rust, so a slip in copying the loop into Lean, or a fault in the Rust compiler, is outside it.
