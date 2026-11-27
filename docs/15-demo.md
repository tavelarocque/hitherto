# Milestone 15: the demo

This is the walkthrough for day 15, the last day of the plan. Nothing in the language or the compiler changed today. The day produced three things: a demo that shows the whole idea in one run, a check that reaches the demo's numbers by a second route, and the README.

## What the demo shows

`python3 scripts/demo.py` has three parts.

The first runs the compiler on the three leak programs and prints what it says. Each is refused, with the feature named, the cause located and a repair suggested.

The second asks what each refused feature would have been if the compiler had let it through, and puts a number on it.

The third compiles the accepted program, `pipeline_fill.hto`, runs it, and repeats the changed-future test on it.

With a real day in `demo/data/` it uses Apple on 30 December 2019. Without one it uses an invented hour of a random walk, so it runs on a fresh clone with no market data at all.

## Getting a leaky series from a compiler that refuses leaks

The second part needs the output of a program that will not compile. There were two ways to get it.

One was to write each leaky feature by hand in pandas. That would have put unverified code at the centre of the demo, in the one place where the reader is asked to believe a number.

The other uses a rule the language has had since day 5: a `label` may look ahead. The same expression, declared a label, type checks. So the demo takes each leak program, changes the word `feature` to `label` on the one offending line, and compiles it. The leaky series comes out of the same generator as everything else, tested the same way.

```
feature smooth = rolling(ret_1s, 10s, centred, mean)     refused
label   smooth = rolling(ret_1s, 10s, centred, mean)     compiles
```

That one word is the whole design of the language in miniature. The compiler never said a centred window is forbidden. It said a centred window is not something you can know at time t, and asked what you were going to use it for.

Beside each leaky series goes the repaired one, changed exactly as the compiler's hint says: trailing for centred, end stamps for start stamps, expanding for full sample.

## What each leak is worth

Two measurements are taken for each pair. The first is the correlation with the price move over the next five seconds. The second is at how many of twenty cut times a row that was already known changed when the data after the cut was replaced.

| Feature | Apple: correlation | Apple: cuts | Random walk: correlation | Random walk: cuts |
|---|---|---|---|---|
| `smooth`, centred window, refused | +0.566 | 15 of 20 | +0.711 | 20 of 20 |
| `smooth`, trailing window | +0.042 | 0 of 20 | +0.058 | 0 of 20 |
| `jump`, start-stamped bars, refused | +0.501 | 7 of 20 | +0.441 | 19 of 20 |
| `jump`, end-stamped bars | +0.074 | 0 of 20 | -0.020 | 0 of 20 |
| `z`, full-sample z-score, refused | +0.058 | 20 of 20 | +0.013 | 20 of 20 |
| `z`, expanding z-score | +0.060 | 0 of 20 | +0.017 | 0 of 20 |

### The two that predict

A centred ten-second mean of one-second returns holds five returns from the past and five from the future. The next five seconds of price movement is the sum of those same five future returns. On a random walk, where nothing can be predicted, that alone fixes the correlation, and it can be worked out by hand.

Let the one-second returns be independent, each with variance σ². Write r with a subscript for the return at a given second. The feature at t averages ten of them:

$$S = \frac{1}{10} \sum_{k=-4}^{5} r_{t+k}$$

The move over the next five seconds is, to first order, the sum of the next five:

$$F = \sum_{k=1}^{5} r_{t+k}$$

The two share exactly five returns, each weighted one tenth in S and one in F, so their covariance is five tenths of σ²:

$$\text{Cov}(S, F) = \frac{1}{10} \cdot 5\,\sigma^2 = \frac{\sigma^2}{2}$$

S is a tenth of a sum of ten independent returns, so its variance is ten hundredths of σ²:

$$\text{Var}(S) = \frac{1}{100} \cdot 10\,\sigma^2 = \frac{\sigma^2}{10}$$

F is a sum of five:

$$\text{Var}(F) = 5\,\sigma^2$$

The correlation is the covariance over the square root of the product of the variances:

$$\rho = \frac{\sigma^2 / 2}{\sqrt{\dfrac{\sigma^2}{10} \cdot 5\,\sigma^2}} = \frac{1/2}{\sqrt{1/2}} = \frac{1}{\sqrt{2}} \approx 0.707$$

The demo measures +0.711 on its invented hour.

The fast way: when a feature averages n independent returns, the target sums h of them, and m are shared, the correlation is

$$\rho = \frac{m}{\sqrt{n\,h}}$$

For the centred window that is 5 over the square root of 50, which is 0.707. For `jump` it is quicker still. A bar stamped with its start holds what the end-stamped bar holds one second later, so the feature at t is the single return of the next second. That is one return, one shared, against a target of five:

$$\rho = \frac{1}{\sqrt{1 \cdot 5}} = \frac{1}{\sqrt{5}} \approx 0.447$$

The demo measures +0.441.

So on data with nothing in it, the two refused features score 0.71 and 0.44, and that score is the leak and nothing else. On Apple they score 0.57 and 0.50. Real returns are not independent and most of Apple's one-second bars had no return that day, so the formula does not apply exactly, and no explanation is offered for the difference beyond that. The repaired features score 0.04 and 0.07.

### The one that does not

The full-sample z-score gains nothing: +0.058 against +0.060 for its repaired version. That is as it should be. It is each value minus one number, divided by another number. A correlation does not move when a series is shifted and scaled by constants.

It is still a leak, and the last column shows it: at all twenty cuts, rows from before the cut changed when the later data did. The two constants are the mean and the spread of the whole day. Every value in the morning depends on what traded in the afternoon. A model trained on it has been told, in every row, how large today's flow turned out to be.

This is worth keeping in mind when someone asks what the compiler is for. It does not refuse features because they score well. It refuses them because they cannot be computed at the time they claim, and a backtest that uses one is describing a strategy that cannot exist. Two of these three would have flattered a backtest. The third would simply have broken on the first live day.

### Why the cuts are not always twenty

On Apple `smooth` shows a changed row at 15 of 20 cuts and `jump` at 7. Neither is a sign of a smaller leak. A feature that reads five seconds ahead changes at a cut only if something in those five seconds has a value, and in `leak_window.hto` and `leak_bar.hto` a second with no trade is missing. `jump` needs a trade in the one second after the cut and another in the second before. On the invented hour, where every second has a price, the counts are 20 and 19.

The repaired features and the accepted pipeline are at zero of twenty on both data sets. Over the twenty cuts the accepted pipeline had 444,772 feature rows known by a cut on Apple, and none changed.

## Checking the demo

A demo prints numbers that people will repeat, so `scripts/check_demo.py` reaches them a second way.

It does not use the label trick. It builds each leaky series from what the leak is.

A ten-second window centred on t covers the same rows as the trailing window that ends five seconds later. So `smooth` is the trailing mean, read five seconds early:

```
label smooth = lead(rolling(ret_1s, 10s, trailing, mean), 5s)
```

A bar stamped with its start is the end-stamped bar read one bar early. So `jump` is the next second's return:

```
label jump = lead(ret_1s, 1s)
```

These two are compiled and compared with the demo's series on every row they share. The z-score is worked out directly, with exact sums for the one mean and the one spread. The forward return comes from the hand-written pipeline of day 12, not from compiled code, and the correlations are recomputed with numpy alone. Every number matches. The check also requires each refused feature to show a changed row at one cut or more, and each repaired one at none.

Those two `lead` lines are the lag rules read backwards. The checker gives a centred ten-second window a lag of plus five seconds, and here is the same statement as a program: it is a trailing window, five seconds early. The rule and the identity are one fact.

Four bugs were planted in the demo: correlating with the last five seconds and not the next, a different future that is the same future, counting rows after the cut as known, and counting a missing value as zero. The check catches all four.

## Where things stand

On the final code, after a clean build, in the sandbox:

The 147 expect tests pass. The lexer, the parser and the checker agree with their references on the six example files and 9,000 random programs each. The generated code agrees with the reference interpreter on 425 programs for each of three seeds. The three example pipelines pass every check on the three real symbol-days, with the same figures as day 14. The demo's numbers match the second route on the invented hour and on Apple, on pandas 3.0.5 and again on 2.3.3.

All 228 planted bugs are caught in one run, which took 1,993 seconds: 203 in the compiler and its runtime, 21 in the real-data scripts and 4 in the demo.

The language has seven functions and fourteen walkthroughs counting this one, and the README now describes a finished thing.

## What is not done

This is the end of the plan, and several things sit outside it.

None of the Python checks have been confirmed on the Mac. The build has, as late as day 12.

The name was settled after this walkthrough was written. Through day 15 the project was called Rocque, a working name that sounded the same as Roc, Rocq and Roq, three existing languages. It is now Hitherto, the compiler is `htoc` and programs end in `.hto`. The walkthroughs were updated to the new names and say nothing else new.

There is no public copy. The repository on GitHub is the private one.

The scope document from before day 1 no longer matches the code. Its plan has fourteen days and no `fill`.

The `diff` exercise from day 8 is still open.

The language has no minimum count for an aggregation, no way to fill from another stream, and it has seen three symbol-days of one kind of data.

## Questions worth being able to answer

**What does the compiler actually stop?**
A feature whose value at time t depends on data that was not available at t, given the lags declared for the inputs. It stops it at compile time, with the cause and a repair.

**How did you get a leaky series to measure, if leaks do not compile?**
A label is allowed to look ahead. The same expression declared as a label compiles, through the same generator.

**Why does a centred ten-second window correlate 0.71 with the next five seconds on a random walk?**
It averages ten returns, five of which are the next five. Shared over the root of the product: 5 over root 50, which is 0.707.

**And the start-stamped bar?**
It is the next second's return. One shared return against a target of five: 1 over root 5, which is 0.447.

**The full-sample z-score did not score any better. Why is it a leak?**
Its mean and spread come from the whole day, so every value depends on later data. Shifting and scaling by constants cannot change a correlation, so it shows nowhere in a score. It shows the first time you try to compute it live.

**How do you know the demo's numbers are right?**
A second script builds the same series from identities, a centred window as a trailing one read early and a start-stamped bar as the next bar, and recomputes every correlation with numpy from a hand-written label. They match, and four planted bugs in the demo are all caught.

**What would you do next?**
Run it on a full quote feed, since a tape of executions gives a mid-price only when something trades. Add a minimum count to aggregations. And point the checker at existing pandas pipelines, which is where leaks actually live.
