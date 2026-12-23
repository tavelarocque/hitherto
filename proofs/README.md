# Formal Soundness Proof (Lean 4)

`HithertoSoundness.lean` formalizes Hitherto's availability-lag type system in standalone Lean 4 (zero external dependencies, `Init` + `omega` only, no `sorry`, no custom axioms) and proves:

- **`expr_sound`**: Every well-typed expression respects its inferred availability lag across `binop`, `shift`, `lead`, bounded-reach operators (`rolling` trailing/centred, `bar` at_end/at_start, `zscore(expanding)`, `minmax(expanding)`, `ewm`), backward `asof`, `fill`, and `full_sample` (`Lag.future`).
- **Panel and universe lemmas**: `sound_present`, `sound_top`, `sound_move_universe`, `sound_across_stream`, and `sound_across_panel`.
- **The backward `asof` loop**: `asofLoop` models the two-pointer loop in `runtime/hto_rt.rs`. `asofLoop_correct` says that on a sorted clock and sorted rows it returns, at each tick, the value of the last row stamped at or before that tick. `causal_semAsof` proves the condition `sound_asof_backward` had assumed. This is about the algorithm, not the compiled Rust.
- **`proofs/rattle/`**: a draft of backward `asof` for Rattle, with its contract. The mathematics is checked by AnTT, the program is not. See `docs/57-proving-the-operators.md`.
- **The `rolling` loops**: `trailLoop_correct` and `centreLoop_correct` say which rows a window holds, `(t - w, t]` and `(t - lo, t + hi]`, and `sound_trailing`, `sound_centred` and `reach_semRollingBar` prove the reach the checker gives each. What is done with the rows is any function, so nothing is said about rounding.
- **The queue of trailing `min` and `max`**: `queueLoop_correct`, with `least_spec` and `least_eq_none`, says that the front of the queue is the least or greatest value of the window, or missing if it has none.
- **The `bar` loop**: `barLoop_correct` says which rows a bar holds and `barLoop_ends` which bars exist. `sound_bar` and `sound_bar_start` prove the reach of each stamp, with the end of the sample held the same. `own_end_leaks` proves that the rule before `docs/53-where-a-stream-stops.md` read the future.
- **The join inside `paired`**: `alignLoop_correct`, and `sound_paired` for its reach.
- **The walk of `across` and `top`**: `seekLoop_correct`, and the conditions of the panel lemmas above proved for `semAcrossStream`, `semAcrossPanel` and `semChoose`.
- **`as_of`**: `asOfLoop_correct` for its loop, `sound_semAsOf` for the lag the checker gives it, the later of the clock's and zero, and `as_of_clock_lag_leaks`: the clock's lag alone, which the checker used until `docs/57`, reads the future.
- **The one-pass loops** of expanding `zscore` and `minmax` and of `ewm`: `scanLoop_correct` and `reach_semScan`, for any body, floating point included.
- **`program_noninterference`**: the main theorem for programs built from the operators above, with nothing assumed about an operator. `scripts/check_lean_lags.py` compares the lags it speaks of, `lagOf`, with the checker's on random programs. `panel_noninterference` is the same for a feature that is a panel.
- **Which symbols there are**: `noninterference_any_symbols` is the main theorem for two samples with different symbols, as when a stock lists after `T`, and `unlisted_symbol_is_silent` says that such a stock shows nothing before it is known. `uncut_stream_shows_a_later_symbol` is the leak `where` and `clip` had.
- **`feature_noninterference`**: For any expression typed with `lag <= 0` (a valid Hitherto `feature`), two input environments that agree on all data available by cut time `T` produce identical outputs at every `t <= T`.

## Checking the proof locally

With Lean 4 (`elan`) installed:

```zsh
lean proofs/HithertoSoundness.lean
```

A zero exit code with no output confirms every theorem is machine-checked with no `sorry`s.
