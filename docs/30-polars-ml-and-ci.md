# Milestone 30: Polars, cross-file tracing, ML split checks, and 0.2.0

## Polars support in `hitherto --lint`

Milestone 29 added `hitherto --lint` for Python and pandas. Many newer time-series pipelines use Polars expressions instead of pandas DataFrames, where the same look-ahead bugs show up under different method names.

`hitherto/linter.py` now tracks Polars idioms alongside pandas:

- `pl.col("name")` and `pl.lit(...)` expression tracking, plus `df.with_columns(...)` (positional `.alias("name")`, list/tuple arguments, and keyword `name=...` arguments).
- Negative shifts, diffs, and percent changes using either pandas `periods=-k` or Polars `n=-k`.
- Whole-column reductions inside `with_columns(...)` (for example Polars `STOCHRSI` or whole-table min-max scaling), promoted from scalar reductions to row-level `future` leaks when assigned as columns.
- Backward fills and interpolation: `.backward_fill()`, `.interpolate()`, and `.fill_null(strategy="backward")`.
- Forward and nearest as-of joins: `df.join_asof(..., strategy="forward" | "nearest")`.
- Causal Polars methods (`rolling_*`, `ewm_*`, `forward_fill()`, `fill_null(strategy="forward")`, and `join_asof(..., strategy="backward")`) remain clean, and `# hitherto: ignore` and `--ignore-labels` work on `with_columns(...)` expressions while still flagging downstream `pl.col(...)` feature reuse of a label column.

## Cross-file helper tracing

Previously, `hitherto --lint` only traced helper functions defined in the same file. When linting a real `.py` file on disk, the linter now resolves local same-repo imports (`from .helpers import fn`, `from pkg.helpers import fn`, `import helpers`, `from . import helpers as h`), parses and caches each local module's top-level functions and `# hitherto: ignore` lines, and evaluates imported helpers with the caller's actual arguments (propagating both return lags and in-place DataFrame column mutations back to the caller). Causes originating in another file include the helper filename (`at helpers.py:line:col`).

## Scikit-learn and ML split leakage checks

Beyond row-level pandas/Polars operations, three common train/test leakage patterns are now flagged directly:

- `train_test_split(...)` without an explicit `shuffle=False` (scikit-learn defaults to `shuffle=True`, mixing future rows into training).
- Non-chronological cross-validators (`KFold`, `StratifiedKFold`, `ShuffleSplit`, `StratifiedShuffleSplit`, `RepeatedKFold`, `RepeatedStratifiedKFold`), with a hint to use `TimeSeriesSplit` or purged walk-forward splits.
- Calling `estimator.fit(X)` on a dataset variable before `train_test_split(X, ...)`, even when `shuffle=False` is passed.

`train_test_split(X, y, shuffle=False)` followed by `scaler.fit(X_train)` and `scaler.transform(X_test)` stays clean, as does `TimeSeriesSplit(...)`.

## JSON, SARIF 2.1.0, and pre-commit

- `--format json` and `--format sarif` (`hitherto.format_json`, `hitherto.format_sarif`) emit structured diagnostics (`HTO001` finite look-ahead, `HTO002` whole-series look-ahead, `HTO000` syntax error) ready for GitHub Code Scanning and editor integration.
- `hitherto --lint` now accepts multiple file/directory paths on one command line, and `.pre-commit-hooks.yaml` exposes `id: hitherto-lint` for direct use with `pre-commit`.

## Verification and 0.2.0

`scripts/check_lint.py` verifies 36 leaky unit cases, 23 honest unit cases, cross-file helper tracing across a multi-file package, 16 dynamic changed-future pandas pipelines, CLI checks (files, directories, `--ignore-labels`, `--format json`, `--format sarif`, and multi-path invocations), and 32 planted bugs in `hitherto/linter.py`. Both compilers (`lib/version.ml` and `hitherto/version.py`) are bumped to `0.2.0`, with `pyproject.toml` reading `hitherto.version.VERSION` dynamically.

## Limits

Cross-file tracing resolves local top-level functions in the same repository; third-party installed libraries, dynamic imports (`importlib`), and cross-file class inheritance are not traced. ML split checks recognize standard scikit-learn names (`train_test_split`, `KFold`, etc.) and single-variable `fit(X)` before `train_test_split(X, ...)`, not custom wrapper splitters or manual `.iloc` splits.
