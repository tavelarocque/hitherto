# Milestone 23: a second code generator, in Python

## Why

To use Hitherto today you need the OCaml compiler, and almost nobody who writes pandas has OCaml installed. The compiled programs never needed it. Only the step that turns a `.hto` file into Python does.

Three of the compiler's four stages already existed a second time in Python. `scripts/lexer_ref.py`, `scripts/parser_ref.py` and `scripts/check_ref.py` were written as test references: each does what its OCaml twin does, and a differential test compares the two on thousands of random programs. The fourth stage, the code generator, had no twin. This milestone writes it. With it, a program can be compiled from start to finish with Python alone. The next milestone turns that into something `pip` can install.

## What was built

`scripts/emit_ref.py` is the generator in Python. It takes what the Python parser and checker produce and writes the same text `htoc` writes, character for character.

```
python3 scripts/emit_ref.py examples/pipeline.hto     # the same output as: htoc examples/pipeline.hto
```

`scripts/check_ref.py` gained one function, `checked_program`, which hands back each declaration with its checked type. Before, the checker only printed them.

`scripts/diff_gen.py` is the test that holds the two generators together.

## How a generator decides what to write

Before it writes a line, the generator asks three questions of every expression, and each has a small function of its own.

What kind of thing is it? A number, one stream, a panel, or a universe. This decides the shape of the Python. A function of one stream is a pandas call. The same function of a panel is the same pandas call wrapped in `hto_rt.each(panel, lambda s_: ...)`, so that it runs once for each stock. Two panels together go through `hto_rt.pair`, and a panel that only looks things up in a stream goes through `hto_rt.beside`.

How far can its rows reach? Bars of a panel run to a fixed moment, and that moment has to be worked out without looking at the panel's rows, or where the rows stop would leak. So the generator carries a small formula for each series: the end of the sample, moved later by a shift, moved earlier by a lead, rounded to a bar. Two series together reach as far as the later one, so a series can carry several formulas, and the generated code takes the latest with `hto_rt.latest`.

Does any row come from a panel? A stream made by `across` does. A stream that only reads such a stream does not: its rows are its own. Bars of the first kind run to the reach. Bars of the second stop at the stream's own last row.

*Note added at milestone 53: every stream's bars now run to the reach, so this third question decides nothing and was taken out of both generators. `docs/53-where-a-stream-stops.md` says why.*

Everything else is text: parentheses where Python needs them, names that collide with Python's words given a trailing underscore, leading zeros taken off whole numbers.

## What agreement shows, and what it does not

The Python generator was written by reading the OCaml one. It is the same design written twice and not two designs. So when the two agree, that shows neither has slipped in the writing. It says nothing about whether the design is right.

What guards the design is the test that was already there. `scripts/diff_emit.py` runs the generated code against an interpreter that shares nothing with either generator, and then changes the future and requires the known rows to stay put. That test got stronger in this milestone, for reasons below.

## The test

`scripts/diff_gen.py` gives every program to both generators and requires the same result: the same Python for a program that is accepted, and the same message at the same place for one that is refused. About three random programs in five are refused, most for a feature that reads the future. So each random program is compiled twice, as written and with every `feature` turned into a `label`, which puts the late forms in front of both generators.

On three seeds of 3,000 random programs:

| Seed | Accepted, with identical Python | Characters of Python compared | Refused, with the identical message |
| --- | --- | --- | --- |
| 0 | 2,688 | 2,385,985 | 3,373 |
| 1 | 2,779 | 2,461,020 | 3,282 |
| 2 | 2,706 | 2,419,044 | 3,355 |

The two agreed on the first run, on all of it. Agreement on a first run proves little by itself, which is why the rest of this section is about how the test was made to fail.

Two things are checked beyond agreement. Everything the two agree on is parsed as Python, so that both being wrong the same way about Python's syntax would show. And the test keeps a list of the 41 forms of code the generators can write, such as `center=True` or `hto_rt.beside(`, and counts the programs each appeared in. On a run of a thousand programs or more, a form that never appeared is a failure, because agreement means nothing for code that was never written.

## What the test found

The count of forms found the first thing straight away. In two seeds out of three, no program made bars run to the latest of several moments. Looking further, no program in `scripts/diff_emit.py` had ever run that code either. It appeared in one expect test, as text. So `hto_rt.latest`, and the matching part of the reference interpreter, had been compiled and never executed by a test. A fixed program now does it, and a planted bug that makes bars run to the earliest moment is caught by the values.

Adding that program found the second thing. It never ran. `scripts/diff_emit.py` sets a data set aside when an output is too long for its interpreter, and it did that for fixed programs too, moving on to random ones without a word. Bars of a panel run to the end of the sample, so a program with one-second bars is over the limit on most data sets. A fixed program is now given another data set until it has been through five, and the script fails if 400 in a row are too long. The fixed programs for many stocks are really run now, and the rows of values compared for them went from 51,712 to 94,408 on seed 0.

The third came from the planted bugs. One of them makes a stream that only reads a stream made from a panel count as made from a panel, so that its bars run on past its own last row. Planted in the Python generator, the random programs missed it. Planted in the OCaml generator, every check that existed before today missed it: only the new comparison with Python saw it. That is a real hole, since the comparison only works while one of the two is right. The execution test now has a program for it and catches it by the values.

The fourth is a limit and not a fix. Durations are 64-bit numbers in the OCaml compiler, and the arithmetic for how far a series reaches wraps round when two very long shifts are added. Two shifts of 292 years each give a reach of minus 1.7 seconds. The Python generator wraps the same way, so the two agree. No output can come of it: pandas refuses the first of those shifts with an overflow error before the reach is used, which was tried on three timestamp resolutions. It is written down in the README's limits.

The fifth is one line of the OCaml generator that can never matter. It decides whether a panel's arithmetic needs parentheses, and a panel's arithmetic is never written anywhere that could need them. A bug planted there changes nothing. It was taken off the list as equivalent and the line was left alone.

## Planted bugs

52 bugs were planted in the Python generator. The first trial caught 46. One of the six was the equivalent one above. The other five each needed something the random programs do not write: a name that is one of Python's newer words, two moved reaches whose order matters, the stream that only reads, a count for `top` with leading zeros, and the 64-bit sum. Each got a line in a program written by hand in `scripts/diff_gen.py`. The names in that program come from Python's own list of reserved words and not from either generator's.

After that, 51 of 51 are caught.

Three more were planted on the other side: the earliest moment in the runtime, the stream that only reads in the OCaml generator, and the leading zeros in the OCaml generator. All three are caught, and the first two by the execution test. The comparison with Python is now one of the checks every planted bug in the compiler is run against.

## State

No OCaml changed in this milestone, and the 189 expect tests are as they were.

The lexer, parser and checker differentials give what they gave at milestone 20 on three seeds of 3,000 programs: the checker accepts 1,163, 1,210 and 1,175, and refuses the rest across 68 kinds of error.

The generator differential is in the table above. It gives the same with pandas 2.3.3, which it only uses to import the fixed programs.

`scripts/diff_emit.py 300` changed, because fixed programs now really run and two were added to. On seeds 0, 1 and 2 it compares 141,967, 159,061 and 161,909 rows of values for single streams, and 94,408, 116,321 and 84,520 for programs with a panel. With the future changed, 65,248, 78,408 and 73,158 rows before the cut stay identical for streams, and 31,226, 29,383 and 39,512 for panels. The lines are the same on pandas 2.3.3.

The checks on real market data print what they printed at milestone 22.

There are 446 planted bugs at this milestone. The 51 in the Python generator and the 3 new ones were run on this tree and all are caught. A run of all 446 was started on this tree and stopped at 62 of 62 caught, so that one full run could be done on the final tree of milestone 25 instead, where the same files live under new names. That run is reported in `docs/25-ci-and-no-ocaml.md`.

## Limits

The Python generator is a port. A mistake in the design would be in both.

The reach arithmetic wraps at 64 bits in both generators. No run can reach it.

At this milestone `python3 scripts/emit_ref.py` compiles one file and prints the result. There is no package yet, no way to compile from a notebook, and the generated code still has to find `runtime/hto_rt.py` by itself. That is the next milestone.

## What can be said now

A Hitherto program can be compiled without OCaml, by a second implementation of all four stages in Python.

The two compilers agree on every one of 9,000 random programs, each compiled two ways: the same Python to the character for the ones accepted, the same message for the ones refused.

Cannot say that the Python generator is independent of the OCaml one. It is a port, and the test of meaning is a different one.

Can say, when asked what the second compiler was good for beyond convenience: writing it found a part of the runtime that no test had ever run, a test that had been quietly skipping the programs written for it, and a bug that would have passed every check.
