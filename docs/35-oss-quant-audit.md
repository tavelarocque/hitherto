# 35. Auditing 25 Open-Source Python Quant Repositories

Running `hitherto --lint --ignore-labels` across 25 popular open-source Python quant, indicator, and backtesting repositories (40.02 s total, zero crashes) surfaced two things:

1. A real bug in `hitherto/linter.py` when merging `if`/`else` environments containing `("__fitted__", var)` tuples after `estimator.fit(X)` inside a conditional branch (fixed in `hitherto/linter.py`, verified against all 34 planted bugs and `scripts/check_lint_extras.py`).
2. Four dynamically verified, reproducible look-ahead bias bugs across three widely used repositories (`peerchemist/finta`, `AI4Finance-Foundation/FinRL`, and `freqtrade/freqtrade-strategies` outside its `lookahead_bias/` folder), each confirmed with an independent changed-future test.

## Methodology

Each repository was shallow-cloned (`git clone --depth 1`) and scanned with `hitherto.linter.run(repo, ignore_labels=True, fmt="json")`. Raw findings (4,455 total; 2,515 in non-test `.py` files) include expected post-hoc evaluation metrics (such as Sharpe/drawdown summaries in `quantstats`, `empyrical`, and `pyfolio`), plotting helpers, and intentionally centered indicators (such as `WILLIAMS_FRACTAL`). We triaged findings in indicator, data-preprocessing, and live strategy modules and accepted a bug only when an independent changed-future script proved that modifying observations strictly after a cut timestamp `t` altered outputs at timestamps `<= t`.

## Verified Findings

| Repository | File & Lines | Pattern Flagged | Changed-Future Verification | Fix |
| --- | --- | --- | --- | --- |
| `peerchemist/finta` | `finta/finta.py:1236-1239` (`TA.STOCHRSI`) | Whole-series `rsi.min()` / `rsi.max()` | Cut at bar 60 of 100: **46/60** pre-cut rows changed, max abs diff `0.2549` | Replace with `rsi.rolling(window=stoch_period).min()` / `.max()` |
| `AI4Finance-Foundation/FinRL` | `finrl/meta/data_processors/processor_yahoofinance.py:506-508` (`df_to_array`) | `df.ffill().bfill()` after unstacking tickers | Ticker B starts on day 20: **20/20** pre-IPO rows changed (max diff `450.0`) when day 20 changes | Forward-fill only (`ffill()`) and mask or drop pre-listing dates instead of `.bfill()` |
| `AI4Finance-Foundation/FinRL` | `finrl/applications/stock_trading/fundamental_stock_trading.py:306` | `processed_full.bfill(axis="rows")` on quarterly EPS/BPS/DPS | Q1 EPS reported on day 20: **20/20** pre-report daily P/E rows changed (`50.0` -> `20.0`) | Group by `tic` and use point-in-time `ffill()` after publication date, never `.bfill()` |
| `freqtrade/freqtrade-strategies` | `user_data/strategies/berlinguyinca/CCIStrategy.py:115-116` & `ReinforcedQuickie.py` (outside `lookahead_bias/`) | `df.resample('1min').interpolate(method='time')` on 5m SMAs | Price jump at `09:44`: **3/3** pre-jump 1m rows (`09:41`..`09:43`) changed, max abs diff `29.28` | Replace `.interpolate(method='time')` with `.ffill()` (or freqtrade's `merge_informative_pair`) |

## Secondary Observations (Not Filed as Bugs)

- `finta/finta.py:2230-2236` (`WILLIAMS_FRACTAL`): uses `rolling(..., center=True)` by definition of a Williams fractal; not a bug, though unsafe if used directly as a live feature without shifting by `window_size // 2`.
- `finta/finta.py:1339-1340` (`VORTEX`): calls `.interpolate(method="index")` on `VMPx / TR`, which reads future bars across any interior `NaN` gap (for example when `TR == 0`).
- `technical/technical/indicators/indicators.py:781` (`fibonacci_retracements`): explicitly documents that `window=0` has look-ahead bias and defaults to `window=120`.
- `AutoTrader/autotrader/indicators.py:469-470` (`find_swings`): uses `.bfill()` on initial diff rows; `renko` (`line 1457`) uses `bricks["Close"].shift(-1)` to pair consecutive brick opens/closes.
