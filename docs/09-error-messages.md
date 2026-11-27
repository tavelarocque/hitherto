# Milestone 9: error messages

This is the walkthrough for day 9 of the build plan. The checker has been correct about what it rejects since day 8. This milestone is about what it says when it does. On day 1, before any code existed, three files were written holding the exact text the finished compiler should print for the three leak programs. The compiler now prints that text, and the tests compare the two byte for byte.

## What a rejection looks like now

```
leak_window.hto:11:18: error: feature reads the future
  feature `smooth` has lag +5s, and a feature needs a lag of zero or less
  cause : rolling(..., 10s, centred, ...) at 11:18 adds +5s
  hint  : use `trailing`, or shift the input back by 5s
```

There are four kinds of line. The first is a position and a short title, which is what an editor shows in its list of problems. The second says what was found, with the name of the feature and its lag. Each cause line names one step that raised the lag, as built on day 8. Each hint line says how to undo the cause above it.

When a lag has several causes, each gets its own hint:

```
t.hto:7:13: error: feature reads the future
  feature `f` has lag +11s, and a feature needs a lag of zero or less
  cause : lead(..., 5s) at 3:9 adds +5s
  hint  : shift the result back by 5s, or make this a `label`
  cause : rolling(..., 10s, centred, ...) at 4:9 adds +5s
  hint  : use `trailing`, or shift the input back by 5s
  cause : bar(..., 1s, ..., at_start) at 5:9 adds +1s
  hint  : stamp bars at their end time, which is the default here
```

## One word changed in the target

The files from day 1 began `leak_window.hto:11:18: feature reads the future`, with no `error:` after the position. Every other message in the compiler has said `error:` since day 2. One of the two had to give.

I changed the target and not the compiler: the three `.expected` files now include the word. The shape `file:line:column: error: message` is the one editors and build tools recognise, and it leaves room for a `warning:` later. Dropping the word everywhere would have matched the old files and made the compiler less useful.

This is a change to an acceptance test made on the day it was due to pass, which is the kind of change that deserves suspicion. It is one word, the rest of each file is untouched, and it is yours to overrule.

## The hints

A hint belongs to a cause and is written when the cause is recorded, at the point where the checker knows the most about it.

A `lead` is told to shift the result back by the amount it led, or to become a `label`, which is usually what a led value is for. A centred window is told to use `trailing`, or to shift its input back by its reach. A start-stamped bar is told that end stamping is the default. A forward asof is told that `backward` is the default. A full-sample z-score is told to use `expanding`.

An input declared with a lag above zero is told how far to shift it, and on a bar grid the hint adds that the shift has to be in whole bars of that grid's width. That is the rule from day 7 turning up as advice: one-second bars that arrive five milliseconds late need a shift of one second.

An annotation that states a later lag than its value needs is told the lag the value really has.

Each hint is stated in terms of its own step. It says how to cancel what that step added, not how to bring the whole lag to zero. In `shift(lead(x, 5s), 4s)` the lag is one second, and the hint under the `lead` still says five. Following it works. It is more than the minimum.

One test checks that hints are true and not merely plausible. It takes rejected features from the other tests, rewrites each the way its hint says, and requires every rewritten program to be accepted.

## Annotations

An annotation that tries to lower a lag gets the same four-part shape with one difference:

```
t.hto:3:9: error: an annotation cannot lower a lag
  `a` is declared with lag +1s, but its value has lag +5s
  cause : lead(..., 5s) at 3:33 adds +5s
  hint  : declare `a` with lag 5s or later, or leave the annotation off
```

The causes are listed without their own hints, and there is a single hint at the end. Here the reader's mistake is the annotation, so the useful advice is the lag they could declare. When the value's lag is `future`, the hint says to leave the annotation off, because a type cannot state `future`.

## Smaller changes

In a message, the lag `future` is now written in backticks, as a term of the language. In a type it is unchanged.

An unknown function gets a hint line listing the six functions that exist.

Every other error keeps its single line. Those messages already named the argument at fault and the choices allowed.

## What did not change

Which programs are accepted, and every type. This was checked mechanically. A script took the expectations recorded on day 8, rewrote them into the new format, and compared the result with today's expectations after removing the hint lines. They were identical. So the only new information in the tests is the hints.

## How it was checked

There are 121 expect tests, four more than on day 8: the comparison with the `.expected` files, the hints for late inputs on each kind of grid, the hints for rejected annotations, and the test that following a hint makes a program pass.

The `.expected` files are compared in two independent places. An expect test checks the library's output under each program's own file name. The differential script runs the real `htoc` binary inside the `examples` folder and compares what it prints with each file. A bug in how the binary prints an error would get past the first and not the second.

The reference checker builds the same titles, causes and hints from its own code, and the two are compared on the whole text. On 9,000 random programs across three seeds they agreed on every type and every message.

Eight more bugs were planted, making 143, and all were caught on the first run, each one by the expect tests. Eight older mutations had to be re-aimed first because the code they targeted was rewritten. The new ones are mistakes in the messages themselves: hints left off a feature error, hints added where they do not belong, a hint that gives the whole window where it should give the reach, a late input on a bar grid not told about whole bars, and `future` printed without its quotes.

## Known limits

There is no "did you mean" for a misspelled name, and no excerpt of the source line with a marker under the fault. Both are common in good compilers and neither is here.

A hint cancels its own cause and does not compute the smallest change that would make the feature pass.

Only one error is reported per run, the first in reading order.

`diff` is still not built. The exercise for it is in `docs/exercise-diff.md`.

The build and all checks were run on OCaml 4.14.1, dune 3.14 and Menhir 20231231 in a Linux sandbox. The Mac uses a newer compiler, which rejected one name on day 8 that this one accepts, so a pass here is not a pass there until it has been run there.

## Questions worth being able to answer

**What are the parts of a lag error?**
A title with the position, a line saying what was found, one line per cause, and a hint under each cause.

**Where does a hint come from?**
It is written when the cause is recorded, by the rule for that operation, which is the place that knows the window, the amount or the grid involved.

**How do you know a hint is right?**
A test rewrites rejected programs the way their hints say and requires each to be accepted.

**Why did the expected files change on the day they were due to pass?**
They lacked the word `error:` that every other message carried. One word was added to them so the compiler keeps the conventional shape. Nothing else in them changed.
