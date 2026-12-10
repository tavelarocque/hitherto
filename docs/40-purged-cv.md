# 40. Cross-validation that cannot leak, worked out from the program

The compiler already refuses a feature that reads the future. A model can still be scored on its own future through the split: a label is allowed to look ahead, and the training rows next to a test fold read the same future prices that the fold is scored on. `hitherto.PurgedSplit` makes cross-validation folds that take those rows out, and it works out how many to take from the program itself, the way the checker works out a lag.

```python
import hitherto
from sklearn.model_selection import cross_val_score

program = hitherto.compile_file("examples/many_stocks.hto")
table = hitherto.frame(program.run(mid=mid, flow=flow, index=index))
X, y = table[program.features], table["fwd_ret"]

cv = hitherto.PurgedSplit(program, n_splits=5)       # walk-forward, purged
cross_val_score(model, X, y, cv=cv)

cv.check(X, train, test)    # any split, made anywhere: raises LeakySplit if it leaks
```

## How far a row reads

Every row a program outputs is computed from input rows stamped in a window around its own time t, from t minus *back* to t plus *ahead*. The checker has always known *ahead*: it is the lag, and `fwd_ret = lead(mid_1s, 5s) / mid_1s - 1` has a lag of +5s. `hitherto.reach(program)` also works out *back* from the same IR the backends are generated from:

| Step | back | ahead |
| --- | --- | --- |
| an input | 0 | 0 |
| `shift(s, d)` | back + d | ahead minus d |
| `lead(s, d)` | back minus d | ahead + d |
| trailing `rolling(s, w, ...)` | back + w | ahead |
| centred `rolling(s, w, ...)` | back + half of w | ahead + half of w |
| `bar(s, w, ...)` stamped at its end | back + w | ahead |
| `bar(s, w, ..., at_start)` | back | ahead + w |
| arithmetic, `fill`, `where`, `clip`, comparisons, `top`, `across` | the larger of the two sides | the larger of the two sides |
| `asof`, `ewm`, expanding `zscore` and `minmax`, `present`, `as_of` | unbounded | ahead |
| forward `asof`, full-sample `zscore` and `minmax`, `ever`, `latest_revision` | unbounded | unbounded |

The numbers are an upper bound. A trailing window on 1-second bars is counted as reaching back its width plus one bar, where the true reach is a little less, so the purge is never short and can be a bar or two long.

On `examples/many_stocks.hto`:

```
<Reach feature momentum: back unbounded, ahead 0s>   `mid_1s` uses asof, which takes the latest row however old it is
<Reach feature imbalance: back 11s, ahead 0s>
<Reach feature strength: back 1801s, ahead 0s>
<Reach label fwd_ret: back unbounded, ahead 5s>
```

`mid_1s = asof(clock, mid)` carries the last mid-quote forward however old it is, and on a thinly traded stock that can be hours. So a row of this program can read any row before it, and the tool says which line makes it so.

## The rule

For a test fold whose rows run from a to b, the protected stretch is every input row stamped from a to b + *ahead*: the test period and everything its labels read. A training row at s reads from s − *back* to s + *ahead*, and is kept only if that misses the stretch:

- before the fold: s + *ahead* < a
- after the fold: s − *back* > b + *ahead*

*ahead* and *back* are the largest over the label and the features the model uses (`columns=` narrows them). All rows at one time go to the same fold, so the stocks of one second are never split.

Two schemes. `walk_forward` (the default) cuts the rows into n_splits + 1 blocks by time and tests each block after the first on the blocks before it, purged; it needs only a bounded *ahead*. `kfold` also trains on rows after the fold, which needs a bounded *back*. With `asof` in the program, k-fold is refused:

```
LeakySplit: k-fold trains on rows after the test fold, and those rows must not read back into it,
but `mid_1s` uses asof, which takes the latest row however old it is, so they can. Use
scheme='walk_forward', which trains on the past alone, or give lookback= if you know how old a
carried value can be, as your own assumption.
```

Without a program, `PurgedSplit(horizon="5s", lookback="60s")` takes the two numbers as given, so the splitter works on features made by any other code. `check(X, train, test)` works on any split: it merges the stretches the test labels read, from each test row's time to that time plus *ahead*, and refuses the split if any training row's reach touches one, naming the first such row.

## How it is checked

`scripts/check_purged_cv.py` tests the rule the way the lag rule is tested, by changing data and watching what moves. For each program, scheme and fold of 4, every input row stamped in the protected stretch is changed: its value rewritten, about a third of the rows deleted and new rows added in between (a symbol's first and last rows are kept, so no bar appears or disappears for that alone). The program runs again, and every training row the split kept must come out the same.

The programs are `pipeline.hto` and `pipeline_fill.hto` on an invented stream, `many_stocks.hto` on the invented panel in which symbols start late, stop early and trade rarely, and two panel programs written for the check: one whose reach is bounded everywhere, so k-fold can be tested, and one with an `asof` and nothing else unbounded.

| Program | Scheme | Training rows kept, over 4 folds | Changed | Largest relative move of a kept value | Rows next to the folds the purge dropped | Of those, changed |
| --- | --- | ---: | ---: | ---: | ---: | ---: |
| `pipeline` | walk-forward | 604 | 0 | 0 | 20 | 16 |
| `pipeline` | k-fold | 717 | 0 | 0 | 216 | 207 |
| `pipeline_fill` | walk-forward | 609 | 0 | 0 | 20 | 16 |
| `many_stocks` | walk-forward | 3,016 | 0 | 0 | 120 | 48 |
| panel, bounded | walk-forward | 921 | 0 | 0 | 48 | 38 |
| panel, bounded | k-fold | 1,092 | 0 | 0 | 297 | 279 |
| panel, `asof` | walk-forward | 3,088 | 0 | 0 | 72 | 24 |

The last column is what makes the test mean something: most of the rows the purge took out do change when the test period changes, so a split that had kept them would have failed. Every kept row matches to the last bit, in k-fold too. That needed the change in docs/41: with pandas' own rolling sums, k-fold rows after a fold moved by up to 3.4e-11 (pipeline) and 6.0e-13 (the bounded panel), although they read none of the changed rows.

The same script also checks:

- `check` passes every split `PurgedSplit` makes and refuses, on three programs, all 4 folds of contiguous blocks with no gap (what `TimeSeriesSplit` gives) and all 4 folds of shuffled k-fold.
- `reach` on 16 one-line programs, one per step and a few combinations, against numbers worked out by hand.
- Seven planted bugs, each caught: a `lead` that adds nothing ahead (caught by the changed-test test, `check` and the reach cases), a trailing window that adds nothing back (changed-test test and reach cases), k-fold forgetting the lookback after the fold (changed-test test and `check`), `check` ignoring the horizon (`check`), and a `bar` or `shift` adding nothing back and `asof` counted as bounded (reach cases only: the reach is conservative by about a bar, so on this data those three under-counts are too small for the changed-test test to see).

It runs in about two and a half minutes and is in CI. `hitherto --lint` now suggests `hitherto.PurgedSplit` where it flags `KFold` on time series.

## One real day

`scripts/demo_purged_cv.py` runs `many_stocks.hto` on the 200 NASDAQ stocks of 30 January 2020, keeps regular hours, and fits a gradient-boosted model (scikit-learn's `HistGradientBoostingRegressor`, 200 rounds, 63 leaves, 50 rows a leaf) to the six features to predict `fwd_ret`, the 5-second forward return. 4,505,231 rows of (second, stock). Scored out of sample three ways, 5 folds each:

| Split | R² | IC (correlation of prediction and outcome) | IC by fold | Folds refused by `check` |
| --- | ---: | ---: | --- | ---: |
| shuffled k-fold | +0.0016 | +0.051 | +0.050 +0.067 +0.060 +0.041 +0.036 | 5 of 5 |
| time blocks, no gap | −0.0120 | +0.033 | +0.024 +0.027 +0.025 +0.048 +0.041 | 5 of 5 |
| `PurgedSplit` | −0.0119 | +0.033 | +0.025 +0.027 +0.025 +0.047 +0.042 | 0 of 5 |

Shuffled k-fold, the default of `train_test_split` and of `KFold(shuffle=True)`, reports an IC about half as large again as the honest one and a positive R² where the honest one is negative: on this day the model does not beat predicting the average. Two things feed that number: each test second has its neighbours in training, sharing four of its five future seconds, and the model is trained on later hours of the same day. Neither is available live.

The purge at the block boundaries changes almost nothing here: it took out 4,875 of 10,926,890 training rows (0.04%), and the IC moved in the third decimal. With five folds over one day and a 5-second label, the boundaries are a sliver of the data. The purge matters in proportion to the label horizon over the fold length: a 20-day forward return on daily data with monthly folds is the case where it decides the answer. That has not been run here.

Timing on the Linux workspace (4 cores, 3 GB): 2 minutes 9 seconds for the whole script, 2.6 GB peak. The numbers are from the runtime of docs/41; with pandas' own rolling sums the features differ in their last bits, and the same run gave fold ICs within 0.003 of these, the same three mean ICs to three decimals, and R² of −0.0126 and −0.0131 for the last two rows. A gradient-boosted model is that sensitive to the last bits of its inputs, which is one more reason to want them fixed.

## What this does not show

- The rule is about input rows shared with the test labels. It does not catch a feature that is stale or a model tuned on the test folds by hand, and it does not decide whether training on later data than the test period (k-fold) is acceptable for a given use.
- Centred rolling windows are still pandas' own, which carry rounding from earlier rows; a program whose features or labels use one is exact to the bit only in walk-forward.
- The reach analysis is tested on the pandas backend. The other backends compute the same definitions and are tested against pandas, not under this check.
- The real-day result is one day, one exchange, one model and one run. It shows how large the shuffled-split error can be, not how large it usually is.
- `frame` puts a stream beside a panel by repeating it for every symbol; a program with only streams gives a table indexed by time alone.
