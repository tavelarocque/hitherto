# Milestone 32: Jupyter notebook linting, vectorized Polars runtime, and 0.4.0

## Jupyter notebook (`.ipynb`) linting

`hitherto/linter.py`, `hitherto/api.py`, and `hitherto/__init__.py` add native look-ahead linting for Jupyter notebooks (`.ipynb`):

- **CLI and directory walks**: `hitherto --lint notebook.ipynb` and `hitherto --lint path/to/repo/` now lint `.ipynb` files alongside `.py` files, while skipping `.ipynb_checkpoints` directories.
- **Cross-cell tracking**: Code cells are concatenated in execution order with line-magic (`%...`), cell-magic (`%%...`), and shell (`!...`) lines sanitized into valid Python comments so AST analysis stays intact across cells. A look-ahead leak defined in cell 1 and consumed in cell 3 is caught with full cause provenance.
- **Cell-aware locations**: Findings report `path/to/notebook.ipynb#cell[N]:line:col` (0-based code-cell index and 1-based line inside that cell), including in `--format json` and `--format sarif`.
- **Python API**: `hitherto.lint_notebook(path, ignore_labels=False)` exposes the notebook analyzer directly.

`scripts/check_lint.py` verifies notebook linting across single-cell leaks, cross-cell leaks, magic sanitization, honest notebooks, directory walks, and CLI JSON/SARIF output, and expands the linter planted-bug suite to 34 of 34 planted bugs caught.

## Vectorized Polars runtime and 200-stock NASDAQ ITCH parity

`runtime/hto_rt_polars.py` replaces the initial Python-loop implementations of `rolling`, `bar`, `top`, and `across` with vectorized Polars and NumPy paths:

- `rolling`: uses Polars' Rust `rolling_*_by` engine.
- `bar`: uses NumPy `bincount` / `reduceat` with Kahan/Welford summation to preserve exact floating-point invariance across pandas and Polars.
- `top` and `across`: use chunked (`_CHUNK = 2048`) pure NumPy cross-sectional reductions with zero `RuntimeWarning`s.

Verified on the real 200-stock NASDAQ TotalView-ITCH day (`2020-01-30`, `examples/many_stocks.hto`, **31,363,813 output rows**):

| Metric | Polars backend | Pandas backend |
| --- | --- | --- |
| End-to-end runtime | 7.76 s (0.09 s parquet load) | 6.64 s |
| NaN mismatches across 31,363,813 rows | 0 | baseline |
| `imbalance`, `excess`, `relative`, `vs_market`, `strength`, `fwd_ret` | bit-for-bit `0.00e+00` diff | baseline |
| `momentum` max relative diff | `1.35e-12` | baseline |
| Infinite values / runtime warnings | 0 / 0 | 0 / 0 |

## Version 0.4.0

Both compilers (`lib/version.ml` and `hitherto/version.py`), the VS Code / Cursor extension (`editors/vscode/package.json`), and `scripts/check_package.py` are updated for `0.4.0`.
