# Milestone 28: a leak in a library

## What was fixed before the measurement

This section was written on 28 November 2026, after the leak hunt found the leak and before the script that measures it was written or run. It is left as it was written. Changes made afterwards are listed further down.

The leak hunt in `leakhunt/` ran 355 indicators from five Python libraries through the changed-future test and found that `STOCHRSI` in finta 1.3 scales RSI by the smallest and largest RSI of the whole table. One public freqtrade strategy, `SimpleStrategies/STOCHRSI.py` in github.com/nateemma/strategies (GPL-3.0, cited and not copied), buys when that value is below 0.2 and sells when it is above 0.8, on 15-minute bars, with RSI and stochastic periods of 14 by default. That strategy also runs filters, stops and parameter search inside its own framework, which is not reproduced here. What is measured is the rule at its core.

Two versions of the indicator, on the same prices:
- As backtested: finta's `STOCHRSI` called once on the whole table, which is what a backtest does.
- As of each bar: the same formula with the smallest and largest RSI taken over the rows up to and including that bar. This is what the indicator would have said at the time. It is computed directly, and checked against calling finta on the rows up to that bar, for every bar of the first five paths, to twelve decimal places.

The rule, for each version: hold nothing until the value is below 0.2 at a bar's close; buy at that close; sell at the close of the first later bar where the value is above 0.8; then wait for the next entry. A position still open at the end is sold at the last close. No stops, no fees, no other filter.

Where the truth is known: 200 invented paths of 2,880 fifteen-minute bars (30 days), each a price that starts at 100 and moves by a draw from a normal distribution with mean zero and standard deviation 0.3 per bar, seeds 0 to 199. The price itself, not its logarithm, takes the steps, so its expected next value is its current value, and for any rule that only uses the past the expected profit of a trade is exactly zero.

What is reported, for each version:
1. Return per trade: the sum over all trades of their returns, over the number of trades, with a standard error that treats each path as one draw, and the t of the paths' totals against zero. The mean of the paths' own means is not used, for the reason found in milestone 26.
2. How many trades, and on how many paths.
3. How often the two versions disagree: the share of the backtest's entries made at a bar where the as-of version was not below 0.2, and the share of bars at which the two values differ by more than 0.01.

How it will be read. The as-of version should be within two standard errors of zero. If it is not, the measurement is wrong and that will be said. The backtested version's figure is the answer, whatever it is, including zero: a leak can exist and be worth nothing to this rule. Disagreement (item 3) is reported regardless, since a backtest that takes trades the live strategy would not take misdescribes the strategy even if it gains nothing from it.

A second route: the trades are found twice, by a loop written plainly bar by bar and by array operations, and must agree exactly; the returns to twelve decimal places.

Not done: no real data, since none at 15 minutes is available here; no claim about the published strategy's own results; no measurement of the window of recent candles that freqtrade gives a strategy when it trades live, which differs from both versions above.

## How it was found

Milestone 26 took a leak that maintainers had already marked and made it a compile error. This one was looked for. The rules for what would count were written down first, in `leakhunt/PLAN.md`, before any code was run: a changed-future test that shows an earlier value move, on default arguments, in something used as a feature rather than a target, and not already described in the project's issues, pull requests, docs or on the web.

`leakhunt/harness.py` runs that test on every indicator five Python libraries expose (ta, pandas-ta, finta, stockstats and freqtrade's technical), 355 of them. Each is computed on 600 rows of an invented price, then on a price that agrees up to a cut and differs after it, at six cuts on three seeds. Before it was pointed at the libraries it was pointed at two honest indicators, which it must pass, and five leaks written for the purpose, which it must catch. It missed one, a warm-up filled backwards, because every cut was at row 100 or later and that leak only reaches a few rows ahead. Cuts at rows 5, 15 and 40 were added and it caught all five.

Nine indicators moved. Eight were already known or are look-ahead by their definition: `ta`'s KST is open as its issue #374, pandas-ta's DPO and Ichimoku cite their own leakage issue, and an Ichimoku chikou span, a Williams fractal, a zigzag and a deviation "over all bars" read the future by what they are. The ninth was finta's `STOCHRSI`. The full table is in `leakhunt/RESULTS.md`.

## The leak

finta 1.3, the latest release and unchanged on its main branch since July 2022, computes the stochastic RSI as

    ((rsi - rsi.min()) / (rsi.max() - rsi.min())).rolling(window=stoch_period).mean()

where `rsi.min()` and `rsi.max()` are the smallest and largest RSI anywhere in the table it was given. Its docstring describes the usual indicator, RSI relative to its high-low range "over a set time period". Every value therefore depends on RSI values that come after it. Computed on the first 301 rows alone and inside 600 rows, 8 of 20 invented paths give different values on all 287 rows that have one, by up to 0.23 on its scale of 0 to 1. On the other 12, nothing later set a new RSI high or low, so nothing moved. It is the pattern of milestone 26 again, inside a library instead of a strategy, and written in Hitherto it is refused:

```
leak_stochrsi.hto:14:21: error: feature reads the future
  feature `stoch_rsi` has lag `future`, and a feature needs a lag of zero or less
  cause : minmax(..., full_sample) at 14:29 uses the whole sample
  hint  : use `expanding`
```

No report of it turned up in finta's 86 issues or its pull requests, searched for every term in `leakhunt/RESULTS.md`, or on the web. Comments on issues could not be read from here. GitHub's code search counts about 429 public Python files that import finta and mention STOCHRSI, a count that includes files computing their own. Two that call finta's: a freqtrade strategy, the one measured below, and a course project that uses it as four model features.

## What the measurement said

The check written into the plan passed. The honest version, as of each bar, made +2.13% per trade with a standard error of 1.37%, a t of 1.54 for the paths' totals, within two standard errors of zero as a rule that only uses the past must be.

| Version | Trades | Paths traded | Return per trade | Standard error | t of totals |
|---|---|---|---|---|---|
| As of each bar (honest) | 111 | 108 | +2.13% | 1.37% | 1.54 |
| As backtested (finta) | 122 | 118 | +2.47% | 1.19% | 2.06 |

The backtested version's figure is +2.47% per trade. The plan said that figure is the answer whatever it is, and here it cannot be told apart from the honest one: with about one trade per path and positions held for days, each trade's return is mostly noise. The rule exits only when the value climbs above 0.8 of the range, which takes a long time, so there are few trades and each is long.

What the leak clearly does is change what the backtest says the strategy did. Of the backtest's 122 entries, 11 (9.0%) were made at a bar where the indicator, as it stood then, was not below 0.2: trades the strategy, running live, would not have made at that moment. At a third of all bars the two versions differ by more than 0.01 on the scale. A backtest of this rule describes a different strategy from the one that would trade.

One comparison was added after the first run and was not in the plan. Paired path by path, the backtest makes +0.33% more per path than the honest version (standard error 0.17%, t 1.91), and the two trade identically on 107 of 200 paths. That is suggestive and no more: it falls short of two standard errors, and it was chosen after the numbers were seen.

## What was checked

- The as-of version equals finta itself run on the rows up to each bar, at all 14,400 bars of the first five paths, to twelve decimal places. The script counts those bars and fails if the count falls short.
- Trades are found twice, by a plain loop and from the arrays of bars where the rule could enter and exit, with returns worked out separately in each. They agree on all 200 paths.
- `leakhunt/planted.py` plants 12 bugs in the measurement script and requires each to make it fail. The first time, 11 of 12 were caught: skipping the check against finta changed no output, since the as-of version was right. The count of checked bars was added, and all 12 are caught.
- In Hitherto: 198 expect tests, one more for the new example; the tokenizer, parser, type checker and code generator differentials agree on 12 example files; the check with no OCaml refuses all 6 leak programs exactly as their files say.
- Hitherto's 552 planted bugs were not run again. No compiler, runtime or checking code changed in this milestone: only a new example, its tests and the documents.

## Changes made after the plan was written

The paired comparison was added. The count of checked bars was added after the planted bug showed the check could stop running unseen. Nothing else changed: paths, seeds, bars, step, periods, thresholds and the statistics are as the plan had them.

## Limits

The paths are invented. The strategy's own filters, stops, parameter search and exchange fees are not reproduced, and nothing here says anything about its published results.

The rule exits so rarely that the measurement has little power. A leak worth a few tenths of a percent per trade would not be seen. "Not measurably profitable on this rule" is the finding, not "harmless".

`STOCHRSI` was the only whole-column minimum or maximum in finta, but the test ran only on indicators that could be called on their defaults. 47 could not, and were not tested.

Nothing has been reported to finta. The leak-hunt scripts need finta and the other libraries installed, so they are not part of Hitherto's own checks or its CI.

## To run it

In an environment with the libraries (`pip install ta pandas-ta finta stockstats technical`), from the repository root: `python leakhunt/harness.py` for the search, `python leakhunt/stochrsi_measure.py` for the measurement, and `python leakhunt/planted.py` for the planted bugs, which takes about ten minutes. The runs above used Python 3.13, pandas 3.0.5, numpy 2.2.6, finta 1.3, pandas-ta 0.4.71b0 with TA-Lib 0.8.3, stockstats 0.6.14, technical 1.7.0, and ta 0.11.0 from its source.
