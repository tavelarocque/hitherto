# Milestone 2: the lexer

This is the walkthrough for day 2 of the build plan. It explains what was built, why each choice was made, and how the work was checked, so that every decision here can be defended without looking at the code.

## What a lexer is for

A compiler never works on raw text for long. The first stage, the lexer, reads the characters of a program and groups them into tokens, which are the words of the language: a keyword, a name, a number, a bracket. The line `let w = 30s` is eleven characters to a text editor and four tokens to the compiler, namely `LET`, a name `w`, `EQUALS`, and a duration of thirty seconds. Everything after the lexer deals in tokens, so whitespace, comments and spelling details stop mattering from this point on.

The lexer has a second job that is easy to underrate. It is the only stage that ever sees where things are in the file, so it has to attach a line and column to every token. The whole point of this language is an error message that says which operation, on which line, made a feature read the future. That message is only as good as the positions recorded here.

## The token set

There are twenty-five kinds of token. Four are declaration keywords (`input`, `let`, `feature`, `label`), six are words used in types (`Stream`, `Num`, `Duration`, `event`, `bar`, `lag`), three carry a value (a name, a number, a duration), eleven are punctuation and operators, and one marks the end of the file.

The interesting decision is which words are reserved. `bar` appears in two roles: in a type, as in `Stream[bar 1s, lag 0ms]`, and as a function, as in `bar(mid, 1s, last)`. The lexer cannot know which role a given `bar` is playing, because that depends on what surrounds it, and looking at surroundings is the parser's job. So the lexer always produces the keyword token `BAR`, and the parser will accept `BAR` wherever a function name is allowed. The cost is one extra alternative in one grammar rule on day 4. The alternative, making `bar` an ordinary name and having the parser compare strings, would spread special cases through the grammar.

Mode words such as `trailing`, `centred` and `full_sample` are deliberately not keywords. They only mean something as an argument to one particular function, so the lexer hands them over as ordinary names and the type checker will decide whether `centred` is a legal mode for `rolling`. This keeps the reserved list short, which matters because every reserved word is a name the user can no longer give a variable.

## Durations

A duration literal is a whole number followed directly by a unit, such as `500ms`, `1s` or `5min`. The lexer converts it at once to a count of nanoseconds held in a 64-bit integer.

The reason is exactness. The type checker's entire job is arithmetic on lags: adding a delay, subtracting a shift, taking a maximum, and comparing against zero. If durations were floating-point seconds, then `0.1s + 0.2s` would not equal `0.3s`, and a feature could be rejected or accepted because of rounding. With integer nanoseconds every one of those operations is exact.

That choice has two consequences, and both are handled as errors with a clear message. A fractional literal such as `1.5s` is rejected with the advice to write `1500ms`, because allowing fractions would mean deciding what `0.3ns` is. A literal too large for 64 bits is rejected too. The range is about 292 years, so no real pipeline will hit it, but the check exists because the alternative is silent wrap-around to a negative number, and a negative lag means "known in the past", which would make a leak look safe. The overflow test divides rather than multiplies, so the test itself cannot overflow.

## Numbers, minus signs and comments

A plain number keeps its text. The lexer stores `0.5` as the string `0.5` and not as a float. The compiler never does arithmetic on these values. It only copies them into the generated Python, and copying text cannot change a digit.

A minus sign is always its own token. `-5ms` is `MINUS` followed by a duration, and `x-1` is a name, `MINUS`, and a number. If the lexer tried to build negative literals it would have to guess whether `x-1` means subtraction, and it would guess wrong. The parser has the context to tell a negative sign from a subtraction, so the decision is left to it.

A comment runs from `#` to the end of the line. The newline itself is not part of the comment, which matters for counting lines.

## Locations

Lines and columns both start at 1, because that is what editors and terminals display. Each token records a start and a stop, where the stop is the position just after the last character. A token `ab` at the start of a line runs from column 1 to column 3. This half-open convention means a token's length is simply stop minus start, and two adjacent tokens share a boundary with no gap or overlap to reason about.

Columns count bytes. For the plain ASCII that programs are written in, that equals characters.

## Why the token type is written by hand

Menhir, the parser generator used from day 3, can generate the token type itself. Here the type lives in its own small module instead, for two reasons. The lexer could be built and tested today without Menhir installed, and the token type has one obvious home that both the lexer and the parser refer to. Menhir supports this arrangement directly, through an option that tells it to use an existing token module.

## How ocamllex chooses

The lexer is written for ocamllex, which takes a list of patterns and turns them into a fast state machine. Two rules decide which pattern wins, and both matter here.

The first is longest match. On the input `1s`, the number pattern could match `1` and stop, but the duration pattern matches both characters, so the duration wins. Without this rule `1s` would become the number 1 followed by a variable called `s`.

The second is that among patterns matching the same length, the earliest one in the file wins. That is why the catch-all pattern for unexpected characters sits last. It matches any single character, including `:` and `+`, and it only gets a turn when no earlier pattern matched that character.

Keywords need no patterns of their own. The name pattern matches any word, and the code attached to it looks the word up in the reserved list. Longest match is also what makes `barn` a name and not `bar` followed by `n`.

## How it was checked

Three independent checks were run, in order of increasing suspicion.

The first is a set of seventeen expect tests. Each feeds the lexer a snippet and compares the printed tokens with a recorded answer. The recorded answers were read by eye before being accepted, with the column numbers counted by hand on the first test. These cover every token kind, every unit, keywords against near-misses, both edges of the 64-bit range, and each error message.

The second is a differential test against an independent reference. A separate tokenizer was written in Python as a hand-rolled character scanner. It shares no code and no technique with the real lexer, so a mistake in one is unlikely to be repeated in the other. A script runs both on the four example programs and on randomly generated programs, and fails on any difference in tokens, positions, error text or exit code. Half the random programs are generated clean, from valid tokens that never touch each other. The other half are adversarial: tokens run together with no space, and a few invalid pieces are mixed in, so the two lexers must also agree on where the first error is. On 9,000 random programs across three seeds, about a third of which end in an error, plus the examples, there were no disagreements.

The third check asks whether the first two can fail at all. Fourteen deliberate bugs were planted one at a time in a temporary copy of the repo: a minute worth six seconds, columns starting at zero, a comment that swallows its newline, an overflow that wraps silently, and so on. All fourteen were caught. Thirteen were caught by both checks. One, a token whose stop equals its start, was caught only by the expect tests, because the token dump that the differential test compares prints start positions only. That is a real blind spot in the differential test, and it is worth remembering when the parser starts using stop positions.

## Known limits

Scientific notation is not supported, and `1e5` produces a slightly misleading error about an unknown unit `e5`. There are no string literals, because nothing in the language needs them yet. Non-ASCII characters are rejected one byte at a time.

The build and all three checks were run on OCaml 4.14.1 with dune 3.14 in a Linux sandbox. The recorded test output is laid out in the style of the newer ppx_expect used in the contracts project. If `dune test` on another machine shows a difference that only moves whitespace, `dune promote` accepts it.

## Questions worth being able to answer

**Why store durations as integer nanoseconds and not as floating-point seconds?**
Because the type checker adds, subtracts and compares lags, and those operations must be exact. In floating point, `0.1 + 0.2` is not `0.3`, so a feature could pass or fail on rounding.

**Why is `bar` a keyword when `rolling` is not?**
`bar` is also part of the type syntax, and the lexer cannot see context. `rolling` only ever appears as a function name, so it can stay an ordinary name.

**Why does the lexer not produce negative numbers?**
It cannot tell `x-1` from `x -1` without context. The parser can, so the sign is left as a separate token.

**What does the differential test prove that the expect tests do not?**
The expect tests cover the cases someone thought of. The differential test covers thousands of cases nobody thought of, and it checks them against an implementation with different failure modes.

**What did the planted bugs show?**
That both checks can fail, and that the differential test is blind to stop positions.
