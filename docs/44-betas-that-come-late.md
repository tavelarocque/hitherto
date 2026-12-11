# 44. Betas that come late

The betas of docs/42 are low. Over the last hour of the 200-stock day, the 40 most traded stocks have a median beta of 0.763 to the index from one-minute returns, and 0.097 from one-second returns. The usual name for this is the Epps effect, and the usual explanation is that two prices seen at different moments look less related than they are. If that were the cause here, a covariance that corrects for it would fix it, and the plan was to add one to the language. It was not the cause, and nothing was added. `examples/market_beta_lagged.hto` does what helps, with the functions the language already has.

## What was tried

The Hayashi-Yoshida covariance pairs every move of one price with every move of the other whose time intervals overlap, so it needs no clock and loses nothing to prices being seen at different moments. A trailing version over (t − w, t] reads only rows in the window, so it would have had the lag rule of `rolling`, and it can be worked out with prefix sums: for one move of the stock over (a, b], the moves of the index that overlap it add up to the index at its first row at or after b less the index at its last row at or before a. `scripts/measure_lagged_beta.py` works it out that way and by brute force from the definition, and the two agree within 9.1e-15 on 300 random cases, shared timestamps included.

On the real day it does not help. From every row of each stock and of the index, the 40 most traded stocks have a median beta of 0.066 over the last hour, lower than the one-second figure.

## Why

The index's variance over the last hour hardly depends on the clock it is measured on: 0.725 on a one-second clock, 0.703 on ten seconds, 0.437 on one minute and 0.650 on five minutes, in price units. So noise in the index is not what pulls the betas down. The covariance does depend on the clock. The median for the 40 most traded stocks is 0.016 on a one-second clock, 0.040 by Hayashi-Yoshida, 0.086 on one minute and 0.193 on five minutes. It keeps growing well past the point where every stock has traded, so the stocks are not merely seen late. They move late: many follow the index a minute or more after it moves. A covariance that corrects for when prices are seen cannot see a move that has not happened yet.

## What helps

A beta on longer returns, or a Dimson beta: the beta on the index's return in the same minute plus the betas on its returns in the minutes before. Over the last hour, from `scripts/measure_lagged_beta.py`:

| Median beta, 40 most traded | Last hour | Last three hours |
| --- | --- | --- |
| One-minute returns | 0.767 | 0.788 |
| Dimson, index lags 0 to 1 | 1.022 | 0.860 |
| Dimson, index lags 0 to 3 | 1.114 | 0.823 |
| Dimson, index lags 0 to 5 | 1.159 | 0.538 |
| Five-minute returns | 1.072 | 0.946 |

One lag recovers most of the gap to the five-minute beta. More lags add more noise than signal: over three hours, lags 0 to 5 give 0.538. `examples/market_beta_lagged.hto` uses one:

```
let same_minute  = paired(ret, index_ret, 60min, trailing, beta, 30)
let minute_after = paired(ret, shift(index_ret, 1min), 60min, trailing, beta, 30)

feature exposure = same_minute + minute_after
```

`shift(index_ret, 1min)` is the index's return one minute earlier, so its lag is minus one minute and `exposure` is a feature. Written with `lead` instead, it would pair each stock with the index's next minute, and the checker refuses that.

## How it is checked

`scripts/check_beta_real_day.py` now runs both `market_beta.hto` and `market_beta_lagged.hto` on the 200 stocks and checks each three ways.

- By hand, with pandas' own rolling `cov`, `var` and `corr`: 138,598 values of `market_beta_lagged.hto` agree within 4.8e-14 relative, and are missing at the same rows. Making the second program pass found a mistake in the hand version: it shifted returns by position where the language shifts timestamps, so it had no row one minute after a stock's last price. With that fixed, `market_beta.hto` agrees on 131,457 values (131,070 before) within 3.3e-13.
- The day changed after each of six cut times: 436,746 feature rows of `market_beta_lagged.hto` at or before the cuts stayed identical to the bit, and its label showed its leak at all six.
- At the end of the day, the median `exposure` over the 40 most traded stocks is 1.003, and the same-minute beta beside it 0.763.

## What this does not show

- That the Dimson beta is the right beta. It is closer to the five-minute beta on this day, and noisier with more lags.
- Anything about stocks that trade every few milliseconds. The 40 most traded of these 200 had a median of 724 rows in the last hour. For assets that liquid, a Hayashi-Yoshida covariance may be the right tool, and this repository has no data to show it.
- More than one day of one exchange. The mid-quote here is known only when the stock traded (README, Limits).
