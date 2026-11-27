# Milestone 17: many stocks

Until now every stream in a program was one stock. That is enough to catch a centred window or a start-stamped bar. It is not enough to say anything about the leak that comes from choosing which stocks to look at, because there is only ever one.

You approved a design for programs that hold many stocks at once: a panel, a universe, and one function that compares stocks at a moment. It is five milestones. This is the first, and it does the part with no new idea in it, on purpose. It adds the two types and lets every existing function work on many stocks. The function that compares stocks, where the new lag rule lives, is the next milestone.

One thing to know before reading on. A program with a panel in it can be checked today and cannot be compiled yet. The compiler says so by name and writes nothing. Generated pandas for panels is milestone 19.

## A panel

```
input mid : Panel[event, lag 0ms]
```

A panel is one stream for each symbol. All of them are on one grid and have one lag, which is why the type looks like a stream's with a different first word.

Which symbols a panel has is decided by the data handed to the program. The program never names a symbol.

A function applied to a panel is applied to each symbol's stream by itself. `shift(mid, 1s)` moves every stock's rows a second later. `rolling(mid, 60s, trailing, mean)` takes each stock's own mean. Nothing in this milestone lets one stock's value depend on another's.

So each function gives a panel exactly the type it gives a stream. Here are the same lines checked twice, once with `p` a panel and once with `p` a stream.

| Line | `p` a panel on the event grid | `p` a stream on the event grid |
|---|---|---|
| `shift(p, 1s)` | `Panel[event, lag -1s]` | `Stream[event, lag -1s]` |
| `lead(p, 2s)` | `Panel[event, lag 2s]` | `Stream[event, lag 2s]` |
| `rolling(p, 10s, centred, std)` | `Panel[event, lag 5s]` | `Stream[event, lag 5s]` |
| `bar(p, 1s, sum, at_start)` | `Panel[bar 1s, lag 1s]` | `Stream[bar 1s, lag 1s]` |
| `zscore(p, full_sample)` | `Panel[event, lag future]` | `Stream[event, lag future]` |
| `fill(p, 0)` | `Panel[event, lag 0s]` | `Stream[event, lag 0s]` |

An expect test holds the two full listings side by side, fourteen lines each, and they differ in that one word.

## Two series together

Arithmetic, `asof` and `fill` take two series. With panels there are three cases.

Two streams give a stream, as before.

Two panels are matched symbol by symbol. The result for a symbol is the stream arithmetic of that symbol's two streams. A symbol that only one of the panels has is not in the result. That last sentence is a definition made here and built in milestone 19.

*Note added at milestone 19: that definition was wrong and was changed before anything was built on it. Dropping a symbol that one panel lacks lets the future show, and so does pairing a stream with a symbol from before the symbol's first row. `docs/19-panels-that-run.md` has both.*

A stream beside a panel is paired with every symbol in turn, and the result is a panel. This is how one index level is set against every stock:

```
feature excess = ret_1s - index_ret
```

In all three cases the grid rule and the lag rule are the ones day 6 gave: the two sides must be on one grid, and the result takes the later lag.

## Why the old rules carry over

The short version: a function on a panel is the same function run once per symbol, so the proof for a stream is the proof for each symbol, and a statement true for each symbol is true for the panel.

In full, in the notation of day 6, with one more index. An input row is now a triple (s, j, u): input s, symbol j, time u. For a stream input there is no j. L_s is the declared lag of input s. For a panel e, write e_i for the stream of symbol i, and D(e, i, t) for the set of input rows behind the value of e for symbol i at time t.

The claim a panel with lag L must satisfy is the stream's claim for every symbol. For every symbol i, time t and row (s, j, u) in D(e, i, t),

$$u + L_s \le t + L.$$

Take any function g of one stream from days 6 to 16. Its rule sends a lag L to a lag L'. What those days proved is this: if a stream x satisfies the claim with L, then g(x) satisfies it with L'.

By definition g acts on a panel one symbol at a time:

$$g(e)_i = g(e_i).$$

Fix a symbol i. The panel claim for e, read for that one symbol, is the stream claim for e_i with lag L. So the stream proof applies to e_i and gives the stream claim for g(e_i) with lag L'. That is the panel claim for g(e), read for symbol i:

$$u + L_s \le t + L' \quad \text{for every } (s, j, u) \in D(g(e), i, t).$$

The symbol i was arbitrary, so the claim holds for every symbol, which is the claim for the panel g(e) with lag L'.

Two series go the same way. For two panels,

$$(a \circ b)_i = a_i \circ b_i,$$

and for a stream x beside a panel,

$$(x \circ b)_i = x \circ b_i.$$

In both, each symbol's result is a stream operation on two streams that satisfy the stream claim, with lags L_a and L_b. Day 6 gives each the lag max(L_a, L_b). The same holds for `asof` and for `fill` from a second series, with the proofs of days 7 and 16.

There is a second fact in this, worth more than the first. When e is an input panel, every row behind g(e) for symbol i is a row of symbol i:

$$D(g(e), i, t) \subseteq \{\, (e, i, u) \,\}.$$

No function in this milestone reads across symbols. That is why nothing new had to be proved, and it is exactly what stops being true at the next milestone.

## What the argument does not cover

It says nothing about which symbols exist. A panel's symbols come from the data. If the file handed in holds only the stocks that are still listed today, the panel is a panel of survivors, every per-stock feature is computed correctly on it, and the checker has nothing to object to.

Day 6 had the same gap for rows: the argument covers values and not whether a row exists. This is that gap one level up. It is the reason for the second type.

## A universe

```
input liquid : Universe[bar 1min, lag 0ms]
```

A universe says, at each bar, which symbols count. It has a lag of its own with the same meaning as any other: the membership at time t is known by t + lag.

That lag is the point of the type. "The stocks in the index on that day" and "the stocks that turned out to trade today" are both sets of symbols at each time. The first is known at the time. The second is known at the close. A type with a lag can tell them apart, and a list of names cannot.

A universe needs a bar grid. Membership is stated bar by bar, and an event grid has no shared moments at which to state it.

In this milestone a universe can be declared, annotated and moved in time. `shift(u, 5s)` gives the members that `u` listed five seconds earlier, so its lag is five seconds less. `lead(u, 1s)` gives the members listed one second later, so its lag is one second more. The argument is day 6's, word for word: the membership at t is the membership of u at t - d or t + d, which was known by the same clock time as before.

Nothing uses a universe yet. It is not a series, so arithmetic and the other functions refuse it, and it cannot be a feature or a label. The functions that take one, and the ones that build one from data, are milestone 18.

## What is refused

| Program text | Message |
|---|---|
| `u + 1` | a universe cannot be used in arithmetic |
| `rolling(u, 5s, trailing, sum)` | the first argument of `rolling` must be a stream or a panel, but this is a universe |
| `fill(q, u)` | the second argument of `fill` must be a number, a stream or a panel, but this is a universe |
| `feature f = u` | a feature must be a stream or a panel, but this is a universe |
| `input v : Universe[event, lag 0ms]` | a universe needs a bar grid, such as `bar 1min` |
| `let a : Stream[event, lag 0ms] = p` | `a` is declared as a stream, but its value is a panel |
| `p + q`, on different grids | the two sides of `+` are on different grids, `event` and `bar 1s` |
| `feature f = lead(p, 5s)` | feature reads the future, with the cause and hint a stream would get |

Six existing messages were reworded, because each said "stream" where a panel can now stand. "Must be a stream" became "must be a stream or a panel", and for `shift` and `lead` "a stream, a panel or a universe". The two messages about grids in `fill` and in `bar` no longer name a stream at all.

`Panel` and `Universe` are now reserved words, like `Stream`. A program that used either as a name no longer parses.

## Checked and not yet compiled

```
$ htoc examples/many_stocks.hto
examples/many_stocks.hto:14:7: error: `mid` is a panel, and a panel can be checked but not yet compiled
  hint  : `htoc --check` reads this program and prints its types
```

The generator looks for the first declaration that is a panel or a universe and refuses the whole program there, before writing a line. If the checker rejects the program for its own reasons, that message comes first, since it is the more useful one.

The order was a choice. Types first means this milestone is small enough to check completely, and the generated code for panels will be written against a checker that is already trusted. The price is that the repository, at this commit, has a feature that is typed and cannot run. It says so in the error, in the README and here.

## The example

`examples/many_stocks.hto` is the filled program of day 14 with `Panel` in place of `Stream` on its two inputs, and one stream added for an index.

```
input mid   : Panel[event, lag 0ms]
input flow  : Panel[event, lag 0ms]
input index : Stream[event, lag 0ms]
...
feature momentum  = fill(rolling(ret_1s, 30s, trailing, mean) / vol_60, 0)
feature imbalance = rolling(flow_1s, 10s, trailing, sum)
feature excess    = ret_1s - index_ret
label   fwd_ret   = lead(mid_1s, 5s) / mid_1s - 1
```

Every line from the day 14 program is unchanged. The checker gives the three features `Panel[bar 1s, lag 0s]` and the label `Panel[bar 1s, lag 5s]`, which are the day 14 types with one word different.

## How it was checked

The expect tests went from 158 to 173. The fifteen new ones cover the two keywords, the two types parsed and printed back, the side-by-side listing above, a stream beside a panel in every position of every two-series function, panels that read the future, grids that disagree, a universe moved and annotated, fifteen misuses of a universe, the bar-grid rule, annotations of the wrong kind, the new example, and the generator's refusal.

The lexer, parser and checker each agree with their Python reference on eight example files and 9,000 random programs, 3,000 for each of seeds 0, 1 and 2. The checker accepted 1,255, 1,299 and 1,259 and rejected the rest across 56 to 58 kinds of error, up from 46 or 47. The generator now writes a panel into 4,743 of the 9,000 programs and a universe into 2,522. Of the 3,813 it gets accepted, 2,010 hold a panel and 574 have a panel as a feature or label.

The generator needed little change for panels, and the reason is the result of this milestone. It keeps a panel under the same heading as a stream, because every expression that is valid for streams is as valid with a panel in it. The references agreed on the first run.

The generated-code test turns panels off in its generator and so draws exactly the programs it drew on day 16: 142,095 value rows on seed 0, the same number. It gained one built check, that four programs with a panel or a universe are turned away with the right message, nothing printed and no file written.

Twenty-four bugs were planted for this milestone, making 272: two in the lexer, two in the parser, one in the printer, three in the type definitions, fourteen in the checker and two in the generator. Twenty-five older bugs had to be pointed at new text, since the checker's lines were rewritten around panels.

The first trial was not clean, in the usual way. Every bug compiled and every one was caught, but five were caught by the expect tests alone. Four were new ones about universes. The fifth was an older one, a `fill` that forgets its causes, which the comparison with the reference had caught on day 16 and now missed. The generator draws different programs once panels are in it, and in a thousand of them it no longer happened to write a refused feature built on a filled late input.

Two changes fixed it. A universe is now put where a series belongs three times as often. And the generator now sometimes writes a feature that is one step away from an input declared late, with the step drawn from every function that leaves a lag alone. A function that dropped the causes is then seen by construction and not by luck. After that all five are caught by the comparison with the reference as well. In the clean run of all 272, which took 2,189 seconds in the sandbox, every one was caught, and each of the twenty-four new ones by at least two different checks.

The real-data check, the demo check and the generated-code test were rerun on both pandas versions and print what they printed on day 16, apart from timings. None of this has been run on the Mac.

## Known limits

A panel program cannot be compiled yet.

Which symbols a panel holds is outside everything proved here. A panel of survivors type-checks.

A panel has one lag. If one stock's data arrives later than the rest, the panel must be declared with the latest lag.

Nothing takes a universe yet, and a universe cannot be on the event grid.

The messages for a wrong number of arguments still describe the first argument as "a stream".

## Questions worth being able to answer

**What is a panel?**
One stream for each symbol, all on one grid and with one lag. Which symbols it has comes from the data.

**What does a function do to a panel?**
It runs on each symbol's stream by itself. The type it gives is the type it gives a stream, with the word `Panel`.

**Why did no lag rule have to change?**
A per-symbol function never reads another symbol. So the proof for a stream applies to each symbol in turn, and what holds for each symbol holds for the panel.

**What happens when a stream meets a panel?**
The stream is paired with every symbol, and the result is a panel with the later of the two lags. Two panels are matched symbol by symbol, and a symbol only one of them has is dropped.

**What is a universe, and why does it have a lag?**
It is the set of symbols that count at each bar. Its lag says how long after a time the membership at that time is known. That is what separates a list known at the time from one known only afterwards.

**Does this milestone catch survivorship bias?**
No. It adds the type that will let the next one say something about it. A panel built from a file of survivors still passes.

**Can I run a panel program?**
Not yet. It can be checked with `htoc --check`. Compiling one gives an error that names the first panel and writes nothing.
