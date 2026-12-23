# Milestone 33: Live streaming backend, `fn`/imports, Lean 4 proof, SSA IR + Rust backend, bitemporal types, and 0.5.0

Version `0.5.0` adds five major capabilities across the language, compiler, runtimes, and verification suite while keeping 100% character-for-character parity with `htoc` on all existing `.hto` programs.

## 1. Live streaming online backend (`--backend stream`)

`hitherto/emit_stream.py` and `runtime/hto_rt_stream.py` compile any type-checked `.hto` pipeline into a zero-dependency, pure-Python (stdlib only) stateful `StreamEngine` (`push`, `push_panel`, `advance`, `latest`, `drain`, `flush`, `replay`), pruning `label`-only bindings so only causal `feature` DAGs (`lag <= 0`) execute live:

- `hitherto --backend stream examples/pipeline_fill.hto` or `hitherto.compile(src, backend="stream").stream()`
- `scripts/check_stream_backend.py`: exact row-for-row pandas parity across single-stock (`pipeline`, `pipeline_carry`, `pipeline_fill`, `pipeline_enough`), panel/universe (`many_stocks`), and `ewm`/`zscore`/`minmax`/shifted-`lead`/shifted-`at_start` pipelines, live cut-time causality, and zero-dependency execution with `pandas`, `numpy`, and `polars` blocked from import.
- Real NASDAQ TotalView-ITCH `MSFT` (`2020-01-30`, 107,931 ticks on `examples/pipeline_fill.hto`): `0.824 s` (`131,015 ticks/s` in pure Python), `0` NaN diffs across every row, `imbalance` bit-for-bit `0.00e+00` (`23,400` rows), `momentum` max relative diff `4.76e-14` (`23,401` rows).

## 2. Lag-polymorphic `fn` definitions and `.hto` module imports

`hitherto/expand.py` and contextual top-level parsing in `hitherto/parser.py` (with zero lexer changes) add reusable, grid- and lag-polymorphic functions and relative `.hto` module imports:

- Single-expression `fn ret(s, w) = s / shift(s, w) - 1` and multi-step `fn mom(s, w) = let ... return ...`
- Relative module imports (`import lib/common`) with circular-import detection
- Hygienic compile-time monomorphization before type checking, so one `fn` works across `Stream` and `Panel`, any grid, and any lag, and runs across all backends (`pandas`, `polars`, `stream`, `rust`). Verified by `scripts/check_functions_and_imports.py`.

## 3. Lean 4 temporal non-interference proof

`proofs/HithertoSoundness.lean` formalizes Hitherto's availability-lag calculus in standalone Lean 4 (`Init` + `omega` only, zero Mathlib dependency, zero `sorry`, zero custom axioms) and proves `expr_sound`, panel/universe soundness lemmas (`sound_present`, `sound_top`, `sound_move_universe`, `sound_across_stream`, `sound_across_panel`), and the main theorem `feature_noninterference`. Verified with Lean 4.36.0 (`lean proofs/HithertoSoundness.lean`).

## 4. Optimizing SSA DAG IR (`--ir`) and compiled Rust backend (`--backend rust`)

`hitherto/ir.py` lowers type-checked programs into a typed SSA DAG and runs three optimization passes: constant/algebraic/shift-fusion folding, global value-numbering CSE (with commutativity for `+` and `*`), and reverse-reachability DCE. `hitherto/emit_rust.py` and `runtime/hto_rt.rs` emit standalone, zero-crate Rust code targeting `rustc -O`. Verified by `scripts/check_ir_and_rust.py` and `rustc -O --crate-type lib`.

## 5. Bitemporal / point-in-time types (`Bitemporal[GRID]`, `as_of`, `latest_revision`)

Closes the restatement-bias gap for revised macro and fundamental data:

- `input gdp : Bitemporal[event]` validates a DataFrame with `event_ts`, `known_ts`, and `value`.
- Direct use of a `Bitemporal` series in features or arithmetic is refused at compile time (`restatement bias`).
- `as_of(clock, gdp)` resolves point-in-time values (`known_ts <= t` and `event_ts <= t`) causally on `clock`'s grid and lag (for both `Stream` and `Panel` clocks). *(Since milestone 57 the lag is the later of the clock's and zero. The clock's alone was wrong for a clock moved later: see `docs/57-proving-the-operators.md`.)*
- `latest_revision(gdp)` carries lag `future`, so it is allowed in a `label` and refused in any `feature`.
- Verified by `scripts/check_bitemporal.py`, including changed-future restatement invariance.

## Version 0.5.0

Both compilers (`lib/version.ml` and `hitherto/version.py`), the VS Code / Cursor extension (`editors/vscode/package.json`), and `scripts/check_package.py` are updated for `0.5.0`.
