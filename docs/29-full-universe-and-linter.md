# Milestone 29: all 2,301 stocks, a Python linter, and 0.1.0

## All 2,301 stocks of one day

Milestone 20 ran `examples/many_stocks.hto` on 200 NASDAQ stocks of 30 January 2020 and stopped there. All 2,301 stocks that had a displayed execution on that day were not tried.

Exporting all 2,392 NASDAQ-listed common stocks from the same tape (`01302020.tape.gz`) yields 2,301 stocks with at least one displayed execution, from ALGR (1 execution) to MSFT (84,125; median 387), with 2,817,682 mid-price rows, 2,274,255 flow rows, and 28,826 QQQ mid rows. On `examples/many_stocks.hto`, the seven outputs contain 358,787,861 rows (zero infinite values).

On an 8 GB MacBook Air (pandas 3.1.1, pyarrow 26.0.1, numpy 2.5.4), the baseline runtime finished that run in 93.71 seconds (109.71 seconds wall time), with a peak memory footprint of 16.40 GB (15.28 GiB), spilling heavily to swap. Two things caused the spike:

1. `hto_rt.top()` and `hto_rt.across()` materialized a full dense `bars x symbols` DataFrame (`23,400 x 2,301`, roughly 430 MB per float64 table) and then held several copies at once while ranking, masking, and computing cross-sectional statistics.
2. Generated `run()` functions kept every intermediate `Panel` and `Universe` dict alive until `return`, even after its last consumer had finished.

Two changes cut peak memory by 59.2%:

- `runtime/hto_rt.py` now runs `top()` and `across()` in row chunks of `_CHUNK = 2048` bars (about 38 MB per chunk instead of 430 MB), concatenating per-symbol slices at the end.
- Both code generators (`lib/emit.ml` and `hitherto/emit.py`) now compute last-use liveness for non-output `Panel` and `Universe` bindings and emit `del <name>` immediately after the statement that last reads them.

With both changes on the same 8 GB machine and the same 2,301-stock day:

| Run | Output rows | Load | Run | Wall | Peak memory footprint |
| --- | --- | --- | --- | --- | --- |
| Baseline | 358,787,861 | 1.20 s | 93.71 s | 109.71 s | 16.40 GB (15.28 GiB) |
| Chunked + dead-var `del` | 358,787,861 | 0.70 s | 50.35 s | 52.45 s | 6.69 GB (6.23 GiB) |

The compiled program was also checked with one changed-future cut (`seed=0`) on all 2,301 stocks: 52.75 s run, 798 stocks stopped or removed after the cut, all 220,675,883 output rows known by the cut stayed identical, and the `fwd_ret` label leak showed.

All existing differential and parity checks were re-run after the change: `scripts/diff_panel.py --quick` (200 stocks, 31,363,813 rows match `many_by_hand` with 0 diff), `scripts/diff_emit.py 300 0` (480 stream programs / 164,081 rows, 220 panel programs / 96,631 rows), `scripts/diff_gen.py 3000 0` (2,689 accepted with 2,393,958 identical characters, 3,375 refused identically, 42 of 42 forms), `dune test`, and `scripts/check_without_ocaml.py`.

## Linting Python and pandas

Milestone 28 found a whole-series look-ahead leak in `finta`'s `STOCHRSI` using a dynamic changed-future harness, and then showed that Hitherto's compiler refuses the same feature written in `.hto`. Most quant pipelines, however, already live in Python and pandas.

`hitherto/linter.py` applies the same row-availability lag model directly to Python source files using only the standard-library `ast` and `tokenize` modules (no extra dependencies). Each tracked expression carries a lag (`<= 0` for causal, `+k` rows for finite look-ahead, or `future` for whole-series operations that no finite `.shift(k)` can repair) together with the exact `line:col` causes and hints that raised it.

What it tracks:

- Look-ahead operators: `shift(-k)`, `diff(-k)`, `pct_change(-k)`, `rolling(..., center=True)`, whole-series reductions (`.min()`, `.max()`, `.mean()`, `.std()`, `.var()`, `.median()`, `.sum()`, `.quantile()`, `.rank()`, etc., and NumPy equivalents like `np.mean()`), `.bfill()`, `.backfill()`, `fillna(method="bfill" | "backfill")`, `resample(..., label="left")`, `merge_asof(..., direction="forward" | "nearest")`, and `.fit_transform(...)`.
- Causal exemptions: trailing `rolling`, `expanding`, and `ewm` windows; `axis=1` / `axis="columns"` cross-sectional reductions; pure scalar math (`np.sqrt(252)`, `math.log(2)`); and whole-series reductions returned as scalar summary metrics (flagged only once broadcast onto a Series or assigned to a DataFrame column).
- Dataflow: local variables, DataFrame column assignments (`df["col"]`, `df.loc[:, "col"]`), conditional branches, and same-file helper functions and class methods (including in-place DataFrame mutations, with bounded recursion depth).
- Practical controls: recursive directory scanning (`hitherto --lint path/to/repo/`), `# hitherto: ignore` inline suppression (parsed via `tokenize` so string literals cannot suppress findings), and `--ignore-labels` (`ignore_labels=True` in Python), which skips findings on label-named targets (`y`, `target`, `label`, `fwd_*`, `future_*`, `next_*`) while keeping their lags in the environment so accidental downstream feature reuse is still flagged.

`scripts/check_lint.py` verifies the linter four ways and runs in both CI jobs: 23 leaky unit cases (including `finta`'s `STOCHRSI` and `freqtrade`'s whole-table minmax), 18 honest unit cases, 16 executable pandas pipelines cross-checked dynamically by mutating rows after a cut, CLI tests on files and directories (including `--ignore-labels`), and 23 planted bugs in `hitherto/linter.py`.

## Version 0.1.0

Both compilers (`lib/version.ml` and `hitherto/version.py`) are bumped together from `0.0.1` to `0.1.0`, with `pyproject.toml` reading the package version dynamically from `hitherto.version.VERSION` and `pyproject.toml` updated with PyPI project metadata.

## Limits

The 2,301-stock run is still one trading day of one exchange, and the changed-future check on all 2,301 stocks used a single cut rather than ten.

`hitherto --lint` is a same-file static analyzer over pandas idioms. It does not trace lags across imported modules, dynamic column names computed at runtime, or arbitrary third-party wrappers, and `--ignore-labels` is a naming heuristic rather than a semantic proof that a column is never fed to a model.
