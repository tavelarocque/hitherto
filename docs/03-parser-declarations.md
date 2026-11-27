# Milestone 3: the parser for declarations and types

This is the walkthrough for day 3 of the build plan. The lexer from day 2 turns text into tokens. This milestone adds the stage after it, for the simplest part of the language: `input` declarations and the types they carry.

## What a parser is for

Tokens are a flat list. `input mid : Stream[event, lag 0ms]` is ten of them in a row, and nothing in that row says that `event` and `lag 0ms` belong together inside the brackets, or that the whole bracketed group is the type of `mid`. The parser's job is to recover that structure and build a tree: a declaration node holding a name and a type, where the type is a stream holding a grid and a lag. Every later stage walks this tree and never looks at tokens again.

The parser is also where a program can first be wrong in a way that involves more than one word. The lexer rejects `1.5s` because that single token is malformed. The parser rejects `input x Num` because the tokens are each fine and their order is not.

## The grammar so far

The grammar is the list of shapes the parser accepts. For this milestone it has five rules.

```
program ::= decl* EOF
decl    ::= "input" IDENT ":" type
type    ::= "Num" | "Duration"
          | "Stream" "[" grid "," "lag" signed "]"
grid    ::= "event" | "bar" DURATION
signed  ::= ("+" | "-")? DURATION
```

The other three declarations (`let`, `feature`, `label`) all contain expressions, and expressions are the next milestone. Until then the target program stops at its fourth line with the error ``syntax error: unexpected `let` ``. That is the expected state today, and one of the tests records it so that the change on day 4 is visible.

## Why a generated parser

There are two common ways to write a parser. One is by hand, as a set of functions that call each other, one per grammar rule. The other is to write the grammar down and let a tool generate the parser. This project uses the second, with a tool called Menhir.

The reason is what happens when the grammar is ambiguous. Arithmetic is the classic case: `a - b - c` and `a + b * c` each have two possible trees, and only one is right. A hand-written parser silently picks whichever tree its code happens to build. Menhir analyses the whole grammar before generating anything, and reports every place where two readings are possible as a conflict at build time. Ambiguity becomes a build message to resolve and not a bug a user finds later. That matters most on day 4, when expressions arrive.

The hand-written style is still used here, but for a different purpose: the reference parser in the test scripts is written that way precisely because it is a different technique.

## Reusing the token type

On day 2 the token type was written by hand so the lexer could be built without Menhir. Menhir has an option, `--external-tokens`, that tells it to use an existing module instead of generating its own type, and the grammar file declares the same tokens so the two stay in step.

One detail was wrong on the first build. Menhir looks for a type with the specific name `token` in that module, and day 2 had called it `t`. The fix was to name the definition `token` and keep `t` as an alias, so nothing else in the code changed.

## Signs belong to the parser

A declared lag can be negative. `lag -5ms` says a value was already known five milliseconds before its timestamp. The lexer produces `MINUS` and then a duration, as it does everywhere, and the `signed` rule in the grammar combines them. This is the payoff for the day 2 decision to keep the minus sign separate: here a minus means a negative lag, and from day 4 the same token will also mean subtraction, and the grammar tells the two apart by position.

## Locations in the tree

Each declaration records three source spans: the whole declaration, the name, and the type. They are kept separately because later errors will want to point at different parts. "This input is declared twice" should point at the name, and "a bar cannot be zero seconds long" should point at the type. Menhir supplies the start and stop of everything a rule matched, so the grammar only has to say which piece each span belongs to.

## Printing the tree back

The milestone's test is that an input line parses and prints back. Printing is done from the tree and not by echoing the source, so the output is canonical: one declaration per line, single spaces, and durations in one standard spelling. That spelling is the largest unit that divides the value exactly, so `60s` prints as `1min` and `1500ms` stays `1500ms`. Zero prints as `0s`.

The consequence is that printing does not always reproduce what was typed. `lag 0ms` comes back as `lag 0s`, and `lag +5ms` comes back as `lag 5ms`. What is guaranteed is weaker and more useful: parsing the printed text gives the same tree again, so printing a second time changes nothing. The same duration spelling will be reused for lags in error messages.

## Errors

A syntax error is reported at the first token that cannot continue a valid program, and the message names that token: ``syntax error: unexpected `]` ``. Running out of input is reported as `unexpected end of file`, at the position where the file ends. The message does not yet say what was expected in its place. That improvement is scheduled for day 9, when all error messages are polished together.

Lexer errors pass through unchanged, and the first problem in the file wins. The parser pulls tokens from the lexer one at a time, so in `input x Num @` the misplaced `Num` is reported and the stray `@` after it is never read.

Some things that look like errors are deliberately accepted here. Declaring the same input twice, or writing `bar 0s`, is grammatical. Those are mistakes of meaning, and the type checker will reject them with the locations recorded above.

## How it was checked

The same three checks as day 2 were applied.

There are fourteen expect tests for the parser, printer and duration spelling, making thirty-one in the project. They cover each kind of type, signs, odd spacing and line breaks, the print-and-parse-again property, and three families of error: a missing piece, a file that ends early, and an extra token.

The differential test compares the real parser against a reference parser written by hand in Python as a recursive-descent parser. The real parser is a table-driven machine generated from the grammar, so the two work in entirely different ways. Random programs are generated in three groups: valid declarations with random spacing, valid ones with tokens run together, and declarations damaged by deleting, inserting, replacing or swapping tokens. Both the printed program and the source spans are compared, along with the error text and position for invalid programs. On 9,000 random programs across three seeds, about half of them invalid, there were no disagreements. They also agreed on the first run, which is weak evidence on its own, and is why the third check exists.

Fourteen new deliberate bugs were planted, covering the grammar, the printer, the duration spelling and the locations: a dropped minus sign, an optional comma, a span that covers the wrong tokens, an error reported at the end of a token instead of its start. With the fourteen lexer bugs from day 2, all twenty-eight were caught. Every one of the new bugs was caught by both the expect tests and the differential test.

Day 2 found a blind spot: a token whose stop position equals its start was invisible to the differential test, because the token dump printed start positions only. The dump now prints both ends, and that bug is caught by the differential test as well.

## Known limits

Error messages name the unexpected token and not the expected one. A keyword used as a name, as in `input lag : Num`, gets the same plain syntax error as anything else.

The build and all checks were run on OCaml 4.14.1, dune 3.14 and Menhir 20231231 in a Linux sandbox.

## Questions worth being able to answer

**Why use a parser generator when the grammar has only five rules?**
For the conflict report. The grammar is about to gain expressions with operator precedence, and Menhir will refuse to build an ambiguous grammar silently. A hand-written parser would pick a reading without saying so.

**Why does printing `lag 0ms` give `lag 0s`?**
The printer works from the tree, where a duration is a count of nanoseconds with no memory of its unit. It prints one canonical spelling. The guarantee is that the printed text parses to the same tree.

**Where is a syntax error reported, and why there?**
At the first token that cannot continue any valid program. Everything before it could still have been the start of something correct, so that token is the earliest point where the mistake is certain.

**Why does the parser accept `bar 0s`?**
Because it is well-formed. Whether it makes sense is a question about meaning, and the type checker answers those with a better message than a syntax error could give.

**What makes the reference parser a real second opinion?**
It is recursive descent written by hand, and the real parser is an LR machine generated from a grammar. A mistake would have to be made twice, in two unrelated techniques, to go unnoticed.
