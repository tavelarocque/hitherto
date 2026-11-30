# Milestone 34: Full Rust panel/bitemporal backend, math & conditional intrinsics, Lean 4 extensions, HTML audit report, and 0.6.0

Version `0.6.0` expands language expressiveness, closes panel/bitemporal parity in the Rust backend, extends the machine-checked Lean 4 soundness proof, and upgrades `hitherto --lint` for team CI adoption.

## Full Rust backend coverage (`examples/many_stocks.hto` + `Bitemporal`)

`runtime/hto_rt.rs`, `hitherto/emit_rust.py`, and `hitherto/ir.py` now cover panels (`end_of_sample`, `bar_until`, `bar_panel`, `pair_pp`/`pair_ps`/`pair_sp`, `beside`), universes (`present`, `ever`, `top`, `across_panel` for `demean`/`zscore`/`rank`), and `Bitemporal` (`as_of`, `latest_revision`). Verified with `rustc -O --crate-type lib` on compiled `examples/many_stocks.hto` (`RUSTC -O MANY_STOCKS VERIFIED`) and `scripts/check_ir_and_rust.py`.

## Math intrinsics and elementwise conditionals across all 4 backends

Added pointwise math intrinsics (`abs`, `log`, `exp`, `sqrt`, `sign`, `clip`) and elementwise comparisons + conditionals (`gt`, `ge`, `lt`, `le`, `eq`, `ne`, `where(cond, a, b)`) across `checker.py`, `ir.py`, and all 4 backends (`pandas`, `Polars`, `stream`, `rust`) with zero lexer or parser changes. Verified by `scripts/check_math_intrinsics.py` and `scripts/check_conditionals.py` (including live Polars execution and look-ahead refusal on `abs(lead(px, 1s))`, `clip(px, 0, lead(px, 1s))`, and `where(gt(lead(px, 1s), 100), 1, 0)`).

## Extended Lean 4 soundness proof

`proofs/HithertoSoundness.lean` adds three machine-checked theorems (zero `sorry`, zero external dependencies, verified with Lean 4.36.0):

- `sound_as_of_bitemporal`: proves formally that revisions published after cut time `T` (`known_ts > T`) cannot alter `as_of(clock, bt)` at any `t <= T`.
- `sound_unary_pointwise`: proves any pointwise unary map preserves `StreamAgree T l`.
- `sound_ternary_pointwise`: proves any pointwise ternary map (`clip` or `where`) respects `lagMax l1 (lagMax l2 l3)`.

## Linter upgrades (`self.*`, `[tool.hitherto]`, `--format html`)

- `self.<attr>` and `self.df['col']` class-attribute tracking across methods in `hitherto/linter.py`.
- `[tool.hitherto]` configuration loaded automatically from the nearest `pyproject.toml` via stdlib `tomllib` (`ignore-labels`, `exclude` globs, default `format`), overridable by CLI flags.
- Standalone dark-mode `--format html` audit report (`hitherto.format_html`) with KPI cards and escaped findings table.
- Verified by `scripts/check_lint_extras.py` alongside `scripts/check_lint.py` (34 of 34 planted bugs caught).

## Version 0.6.0

Bumped `hitherto/version.py`, `lib/version.ml`, and `editors/vscode/package.json` to `0.6.0`.
