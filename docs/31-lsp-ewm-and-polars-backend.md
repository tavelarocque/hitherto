# Milestone 31: LSP server, `ewm`, Polars backend, and 0.3.0

## Language Server Protocol (`hitherto --lsp`)

`hitherto/lsp.py` adds a zero-dependency LSP 3.17 server over stdio (`hitherto --lsp` or `hitherto --lsp --ignore-labels`) using only Python's standard library (`json`, `sys`, `urllib`). Editors that speak LSP (VS Code, Cursor, Neovim) can run it to get live look-ahead diagnostics as you type:

- `.py` files run through `hitherto.lint`, publishing `HTO001` (finite look-ahead) and `HTO002` (whole-series look-ahead) diagnostics with clickable `relatedInformation` spans pointing to the exact cause lines (including across local imported helper files), plus a quick-fix `codeAction` (`Suppress with # hitherto: ignore`). Syntax errors emit `HTO000` without crashing the server.
- `.hto` files run through `hitherto.check`, publishing `HTO-COMPILE` diagnostics live on edit.

`scripts/check_lsp.py` spawns `python3 -m hitherto --lsp` over real stdin/stdout pipes and verifies `initialize`, Python and `.hto` diagnostics, `relatedInformation`, quick-fix `codeAction`, syntax error handling, `--ignore-labels`, `didClose`, and clean `shutdown`/`exit`.

## `ewm(s, halflife, mean | std)`

Hitherto's language now includes a causal time-decayed exponential moving operator, `ewm(s, halflife, mean | std)`, implemented across both compilers (`lib/check.ml`, `lib/emit.ml`, `hitherto/checker.py`, `hitherto/emit.py`), the pandas runtime (`runtime/hto_rt.py`), the Polars runtime (`runtime/hto_rt_polars.py`), and the reference interpreter (`scripts/eval_ref.py`).

- **Type and lag rule**: `s` is a `Stream` or `Panel`, `halflife` is a compile-time-known positive `Duration`, and `how` is `mean` or `std`. At each timestamp $t$, non-missing observations at $u \le t$ are weighted by $2^{-(t - u)/h}$. Because only past and present rows are read, grid, shape, lag, and causes are unchanged (a late input passed through `ewm` is still refused as a feature).
- **Numerical implementation**: `hto_rt.ewm` uses a strictly forward O(n) weighted Welford recurrence rather than relying on pandas' `ewm(times=...).std()`, which is unsupported on several pandas versions. Constant histories return exact `mean = value` and `std = 0.0` (for count >= 2). Verified against `scripts/eval_ref.py` to `1e-11` on irregular timestamps, NaNs, constant series, and panels, plus changed-future invariance.

## Polars code-generation backend (`--backend polars`)

`hitherto/emit_polars.py` and `runtime/hto_rt_polars.py` add a Polars code-generation backend alongside the existing pandas backend:

```
hitherto --backend polars examples/pipeline.hto
hitherto --backend polars examples/pipeline.hto -o out_polars.py
```

In Python, `hitherto.compile(src, backend="polars")` and `hitherto.compile_file(path, backend="polars")` run the exact same type checker and emit Python operating on `pl.DataFrame` streams (`ts` and `value` columns), `dict[str, pl.DataFrame]` panels, and `dict[str, pl.Series]` universes. `scripts/check_polars_backend.py` verifies that all 7 accepted programs compile to valid Polars ASTs, all 6 `examples/leak_*.hto` programs are refused with identical `CompileError` messages, CLI invocation passes, and live Polars execution matches `scripts/eval_ref.py` to `1e-11`.

## Version 0.3.0

Both compilers (`lib/version.ml` and `hitherto/version.py`) are bumped from `0.2.0` to `0.3.0`, and `pyproject.toml` installs `hto_rt_polars` alongside `hto_rt` (with `polars>=1.0` as an optional extra).

## Limits

The Polars backend currently lives in the Python compiler (`hitherto --backend polars`), not in `htoc`; `htoc` and `hitherto` still match character-for-character on the default pandas backend (`scripts/diff_gen.py 1000 0`: 913 accepted with 844,298 identical characters, 1,151 refused identically, 42 of 42 forms). Live Polars execution was verified on synthetic streams and panels, not yet on the 200-stock or 2,301-stock NASDAQ ITCH day.
