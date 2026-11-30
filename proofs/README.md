# Formal Soundness Proof (Lean 4)

`HithertoSoundness.lean` formalizes Hitherto's availability-lag type system in standalone Lean 4 (zero external dependencies, `Init` + `omega` only, no `sorry`, no custom axioms) and proves:

- **`expr_sound`**: Every well-typed expression respects its inferred availability lag across `binop`, `shift`, `lead`, bounded-reach operators (`rolling` trailing/centred, `bar` at_end/at_start, `zscore(expanding)`, `minmax(expanding)`, `ewm`), backward `asof`, `fill`, and `full_sample` (`Lag.future`).
- **Panel and universe lemmas**: `sound_present`, `sound_top`, `sound_move_universe`, `sound_across_stream`, and `sound_across_panel`.
- **`feature_noninterference`**: For any expression typed with `lag <= 0` (a valid Hitherto `feature`), two input environments that agree on all data available by cut time `T` produce identical outputs at every `t <= T`.

## Checking the proof locally

With Lean 4 (`elan`) installed:

```zsh
lean proofs/HithertoSoundness.lean
```

A zero exit code with no output confirms every theorem is machine-checked with no `sorry`s.
