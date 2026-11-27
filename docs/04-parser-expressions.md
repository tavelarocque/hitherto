# Milestone 4: expressions and the rest of the declarations

This is the walkthrough for day 4 of the build plan. Day 3 could parse `input` lines. This milestone adds expressions and the `let`, `feature` and `label` declarations, which completes the grammar for v0. The whole target program now parses and prints back, which is the first of the plan's three checkpoints.

## The problem expressions create

Everything parsed so far had exactly one reading. Expressions do not. The natural way to write the rule is

```
expr ::= expr "+" expr | expr "-" expr | expr "*" expr | expr "/" expr | ...
```

and under that rule `a - b - c` has two trees. One subtracts `b` from `a` and then subtracts `c`. The other subtracts `c` from `b` first and subtracts the result from `a`. They give different numbers, so the choice is not cosmetic. `a + b * c` has the same problem between its two operators.

There are two standard fixes. One is to rewrite the grammar in layers, with one rule for sums, one for products and one for atoms, so the structure of the rules forces the right tree. The other is to keep the natural rule and declare the precedence of the operators separately. This project uses the second, because the grammar stays readable and the precedence is stated once, in three lines:

```
%left PLUS MINUS
%left STAR SLASH
%nonassoc UMINUS
```

Later lines bind tighter. `%left` means operators on that line group to the left.

## How the declarations are used

It helps to see what the generated parser is doing when it meets an ambiguity. It reads tokens left to right, and at each step it either takes the next token or finishes a piece of tree it has already seen enough of.

Take `a - b - c`. After reading `a - b`, with the second minus coming next, the parser could finish `a - b` now, or take the minus and keep going. Finishing now gives `(a - b) - c`. Taking the minus gives `a - (b - c)`. Both operators have the same precedence, so the `%left` on their line decides: finish now. That is left grouping.

Take `a + b * c`. After reading `a + b`, with a star coming next, the same choice appears. This time the star is on a later line than the plus, so it binds tighter, and the parser takes the star. The product is built first and the sum is finished afterwards.

Without those three lines, Menhir would report both situations as conflicts when the project is built. With them, the build is silent, which was checked.

## The leading minus

A minus at the start of an expression is a different operation from subtraction, and it uses the same token. The third declaration line gives it its own precedence, tighter than everything else, under the made-up name `UMINUS`. The rule for a leading minus refers to that name.

The effect is that `-a * b` means `(-a) * b`, the way it does in arithmetic and in most languages. The test that pins this down also covers `a - -b`, which is a subtraction of a negated value, and `- -a`.

## Parentheses leave no node

`(a + b) * c` and `a + b * c` differ only in the tree. Once the tree is built, the parentheses have done their job, so there is no "parenthesised expression" node. That keeps every later stage from having to look through one.

The one thing recorded is the span. When the parser reads `(a + b)`, the addition's span is widened to include the brackets. The rule this preserves is simple to state: a node's span is the full text the user wrote for that expression. An error underline will then cover what the user sees as the expression, brackets and all.

## Calls and names

A call is a function name, an opening bracket, zero or more expressions separated by commas, and a closing bracket. The function name is an ordinary name or the word `bar`. This is where the day 2 decision to make `bar` a keyword is paid for, with exactly one extra line in the grammar.

Mode words are not special here. In `rolling(ret_1s, 60s, trailing, std)` the parser sees four argument expressions, two of which happen to be the names `trailing` and `std`. Whether those are legal modes for `rolling` is a question for the type checker. A trailing comma, as in `f(a,)`, is rejected.

## The four declarations

`let` binds a name to an expression and may carry a type annotation: `let x : Stream[bar 1s, lag 0ms] = ...`. The annotation is optional because the checker will compute the type anyway, and when one is written the checker will compare the two.

`feature` and `label` take no annotation. Their whole purpose is to have their lag computed and judged, so writing one down would be either redundant or wrong. `feature x : Num = 1` is a syntax error at the colon.

## Printing with the fewest parentheses

Printing a tree back as text means deciding where brackets are needed, because the tree no longer has them. The printer gives each operator a binding strength, matching the grammar, and applies one rule: a sub-expression gets brackets when it binds more loosely than its position requires. The left side of an operator may be as strong as the operator itself. The right side must be strictly stronger. That asymmetry is left grouping seen from the other direction: `(a - b) - c` prints as `a - b - c`, and `a - (b - c)` keeps its brackets.

The printer also keeps `a + (b + c)` bracketed, even though addition is associative in school arithmetic. The tree says the right-hand sum happens first, and in floating-point arithmetic the order can change the last digits. The printer's job is to reproduce the tree, not to simplify it.

## How it was checked

There are now forty-six expect tests, sixteen of them new. The new ones look at a parsed expression in three ways. One prints it fully bracketed, such as `(- (- a b) c)`, so the grouping can be read at a glance. One prints the canonical text. One prints the tree with the span of every node.

The reference parser was extended with a different technique from the real one. The real parser resolves operators through the precedence declarations and generated tables. The reference uses precedence climbing, a hand-written loop that parses one operand and then keeps absorbing operators as long as they are at least as strong as a moving threshold. On 9,000 random programs across three seeds, about four in ten of them invalid, the two agreed on every printed program, every tree, every span and every error position.

A second check was added, and it is worth understanding why the obvious version of it would not work. The goal is to prove the printer never changes a program's meaning. The obvious test is: print, parse the output, print again, and compare the two texts. That test passes even when the printer is badly broken. If the printer drops brackets that the tree needs, the first output is wrong, but parsing that wrong text and printing it again gives the same wrong text. The texts match and the bug hides. So the check compares trees and not texts: the tree of the original program must have the same shape as the tree of its printed form. Every valid random program passed.

Twenty new deliberate bugs were planted, making forty-eight, and all were caught. Two things came out of that run that were not planned.

The first is that one bug, an addition whose span covered only its right operand, was at first caught by the differential test alone. No expect test happened to show the span of a plain addition, since the one test that displayed spans used a bracketed sum, where the widening rule overwrites the span and hides the bug. A test for an unbracketed operator was added, and all forty-eight bugs are now caught by the expect tests as well.

The second is that two bugs from day 3 stopped applying. Each replaces a specific piece of grammar text, and after today's additions that text appeared in several rules. The script refuses to guess: it reported both as not applied and exited with a failure. They were rewritten to target the `input` rule specifically. A mutation script that silently skipped what it could not apply would have reported success while testing less than it claimed.

## Known limits

There are no comparison or boolean operators, because v0 has no conditionals to use them. Syntax errors still name the unexpected token without saying what was expected. Both are deliberate and the second is scheduled for day 9.

The build and all checks were run on OCaml 4.14.1, dune 3.14 and Menhir 20231231 in a Linux sandbox.

## Questions worth being able to answer

**Why is `a - b - c` ambiguous, and how is it resolved?**
The rule `expr - expr` can be applied to it in two ways. The line `%left PLUS MINUS` tells the parser to finish the left subtraction before starting the right one, giving `(a - b) - c`.

**Why declare precedence instead of writing the grammar in layers?**
Both work. Declarations keep the grammar to one readable rule and state the precedence in one place, and Menhir still reports any ambiguity the declarations do not cover.

**Why is there no node for parentheses?**
They only affect which tree is built. Keeping a node would force every later stage to look through it. The span is widened so error messages still cover the brackets.

**Why is comparing printed text not enough to test the printer?**
A printer that drops needed brackets produces wrong text that is stable under parsing and printing again. Only comparing trees shows that the meaning changed.

**What did the planted bugs find this time?**
A gap in the expect tests, where no test showed the span of an unbracketed operator, and two stale mutations that the script correctly refused to apply.
