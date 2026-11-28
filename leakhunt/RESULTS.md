# Leak hunt: results

This file was written before `docs/28-a-leak-in-a-library.md` and is kept as it was, apart from the last section.

Run 2026-11-28 under the rules in PLAN.md (md5 9decb93c, written 17:58 UTC before any testing), in a throwaway Python 3.13 environment with pandas 3.0.5 and numpy 2.2.6.

## What was run, and the change made to the plan
PLAN.md said to test every pattern match. The harness tested more than that: every indicator each library exposes, 355 of them, on default arguments. 47 more could not be called on defaults (28 stockstats names that need a window in the column name, 14 finta functions broken on current pandas or not implemented, 5 technical functions that return no numbers or need extra columns) and were not tested.

Each indicator ran on 600 rows of an invented daily OHLCV path, then again on a path that agrees up to a cut and differs after it, at cuts 5, 15, 40, 100, 300 and 500 on seeds 0, 1 and 2. The harness was first shown to pass two honest indicators and catch five planted leaks. Its first version missed a backward-filled warm-up because every cut was at row 100 or later, so the early cuts were added before the libraries were run.

Libraries: ta 0.11.0 (from its source, it has no wheel), pandas-ta 0.4.71b0 (with TA-Lib 0.8.3 present, as pip installs it), finta 1.3, stockstats 0.6.14, technical 1.7.0.

## The 9 indicators whose earlier rows moved
| Indicator | Rows affected | Status |
|---|---|---|
| finta.STOCHRSI | every row, whenever later data sets a new RSI high or low | Find: see below |
| ta.KSTIndicator | the first 51 rows (warm-up) | Known: bukosabino/ta issue #374, open; also #181 and PR #324 |
| pandas_ta.dpo | every row, by `centered=True` | Known: its own docstring cites pandas-ta issue #60 |
| pandas_ta.ichimoku | every row, chikou span | Known: its own docstring cites issue #60; by design |
| finta.ICHIMOKU | every row, chikou span | By design (the chikou span is the close shifted back) |
| pandas_ta.tos_stdevall | every row | By design: documented as the deviation over all bars |
| finta.WILLIAMS_FRACTAL | rows near the cut | By design: a fractal needs bars on both sides |
| pandas_ta.zigzag | rows near the cut | By design: a zigzag redraws its last leg |
| pandas_ta.smc | the first 6 rows | Warm-up backward fill. Not checked for prior reports: the pandas-ta repository could not be searched from here |

The ta indicators that fill a warm-up with a whole-series mean in their source (TRIX, DPO, Vortex) did not move: in each the filled rows are made missing again by a window with a minimum count.

## The find: finta's STOCHRSI
`TA.STOCHRSI` in finta 1.3, the latest release and unchanged on the main branch (last commit 2022-07-24), scales RSI by the smallest and largest RSI of the whole table:

    ((rsi - rsi.min()) / (rsi.max() - rsi.min())).rolling(window=stoch_period).mean()

Its own docstring says the range is taken "over a set time period". Computed on the first 301 rows alone and inside 600 rows, 8 of 20 seeds give different values on all 287 rows that have one, by up to 0.23 on its 0 to 1 scale. The other 12 seeds are unchanged because their later rows set no new RSI extreme. A StochRSI with a 14-row window, put through the same test, changes nothing. It is the same pattern as the four freqtrade strategies of milestone 26, inside a library, and the only whole-column min or max in finta.

Prior reports: none of finta's 86 issues or its pull requests found by the GitHub search API for STOCHRSI, stochastic RSI, look-ahead, lookahead, leak, data leakage, whole, entire, future or min() describes it. Issue #25 (Future Bias) is about VORTEX's shift(-1) and #71 about MACD's dependence on where the data starts. A web search found nothing either. Comments on issues could not be read from here. finta's README warns in general that bugs are expected and some indicators may not be accurate.

Who calls it: GitHub code search counts about 429 public Python files that import finta and mention STOCHRSI, which includes files that compute their own. Two that call finta's: nateemma/strategies SimpleStrategies/STOCHRSI.py, a freqtrade strategy updated Oct 2026 that buys when it is below 0.2 and sells above 0.8, and william-allen-harris/cqf, which uses it as four model features. Neither was measured.

## Not done
Nothing has been reported to finta or anyone else. The pandas-ta smc warm-up has not been checked for prior reports. What the leak does to the rule of the freqtrade strategy above was measured afterwards, on invented prices: see `docs/28-a-leak-in-a-library.md` and `leakhunt/stochrsi_measure.py`.
