# Exercise: add `diff` yourself

Everything in this compiler so far was built for you. This piece is yours. It is small, it touches every part of the pipeline once, and there is a script that tells you when it is right without telling you the answer.

## What to build

`diff(s, d)` is the change in a stream over the last `d`:

```
diff(s, d)  =  s - shift(s, d)
```

`diff(mid_1s, 1s)` is how far the mid-price moved in the last second. After this exercise, a program can write `diff(mid_1s, 1s)` and the checker gives it the type it would have given `mid_1s - shift(mid_1s, 1s)`.

The definition is the specification. Whatever the written-out form does, `diff` must do: the same grid, the same lag, the same causes, and an error in the same situations.

## How you will know it is right

```
dune build && python3 scripts/exercise_diff.py
```

The script has four parts, and each prints pass or fail. Right now parts 1, 2 and 4 fail and part 3 says the reference checker does not know `diff`. It compares about 350 programs that use `diff` against the same programs with the definition written out by hand, so it can judge your rule without stating it. Adding `--show` prints both outputs where they differ. Try to get as far as you can before using it, since that flag gives the rule away.

## Step 1: work out the lag rule on paper

Do this before opening any file. Write `diff(s, d)` as the subtraction it stands for. Say `s` has lag L.

Two cases from `docs/06-lag-rules.md` are all you need: the one for `shift`, and the one for arithmetic on two streams. Work out the lag of each side of the subtraction, then the lag of the whole.

Then answer three questions, in writing:

1. What is the lag of `diff(s, d)` in terms of L and d?
2. A duration in this language is never negative. Where did you use that?
3. Which side of the subtraction is the later one, and so whose causes does the result keep? Is there a value of d where the two sides are equally late, and what happens to the causes then?

Your answer to the first question is the rule you are about to implement. If it surprises you, check it against a number: take L as five milliseconds and d as one second.

## Step 2: read the function you will model yours on

Open `lib/check.ml` and find `moved`. It is the function behind both `shift` and `lead`. Read it line by line until you can say what each line is for. In an editor with the OCaml extension, hover over `stream_arg`, `duration_arg` and `whole_bars` to see their types, and jump to their definitions.

It does six things in order:

1. It matches on the argument list, and anything other than exactly two arguments is an error at the whole call.
2. It checks both arguments, the stream first, then the duration.
3. It requires the first to be a stream and takes its grid and lag.
4. It requires the second to be a duration whose value is known, and takes that value.
5. On a bar grid, it requires the amount to be a whole number of bars.
6. It builds the result: the grid, the new lag, and the causes.

Your function does the same six things. Only the sixth differs, and step 1 told you how.

## Step 3: write it

Add a function for `diff` next to `moved`, and one line in `expr` that sends the name `diff` to it. Look at how `"shift"` is dispatched.

Then `dune build`. The compiler will tell you about any type that does not line up. Read its message from the top: the first error is the real one.

Run the script. Parts 1 and 2 should pass. If part 2 fails, it shows the message it expected next to the one you produced, and the difference is usually a word or a position.

Once it passes, ask yourself whether your function repeats `moved` almost exactly. If it does, there is a shorter way to write it using `moved` itself. Finding that is optional and worth a few minutes.

## Step 4: teach the reference checker

Open `hitherto/checker.py` (it was `scripts/check_ref.py` until milestone 24) and find `check_moved`, then the place in `check_expr` where `"shift"` and `"lead"` are recognised. Add `diff` there. The reference is deliberately a second, independent implementation, so write it from your rule and not by translating your OCaml.

Run the script again. Part 3 should pass.

## Step 5: make the random programs use it

Open `scripts/diff_check.py` and find where `stream_expr` chooses between `"shift"` and `"lead"`. Let it sometimes choose `"diff"`. Then run the differential test on three seeds:

```
python3 scripts/diff_check.py 3000 0 && python3 scripts/diff_check.py 3000 1 && python3 scripts/diff_check.py 3000 2
```

All three must report agreement. If they do not, the script prints the program the two checkers disagree on. One of them is wrong, and working out which is the useful part.

## Step 6: write expect tests

Add a test to `test/test_check.ml`. Copy the shape of `"lead raises the lag by its amount and keeps the grid"`. Cover at least: a `diff` on an event stream, one on a bar stream, one on a late input used as a feature, and one wrong use.

Leave the expectation empty, as `[%expect {||}]`, and run `dune test`. It prints what the checker produced as a diff. Work out by hand what each line should be and compare. Only when every line matches your own answer, run `dune promote` to record it. Promoting output you have not checked records a bug as the expected behaviour.

## Step 7: plant a bug

Open `scripts/planted_bugs.py` and add one entry at the end of the list: a description with the word diff in it, the file, a piece of your code that appears exactly once, and a wrong version of it. A good one is the mistake you were most likely to make in step 1.

Run `python3 scripts/planted_bugs.py`. Your bug must show as caught. If it shows as missed, your tests have a hole, and that is worth more than the bug.

Run the exercise script one last time. All four parts should pass.

## Step 8: write the argument

Add a short section to the end of this file, in the style of the cases in `docs/06-lag-rules.md`: the definition, the set of input rows behind the result, and the chain of inequalities that ends at your rule. It is about five lines, and it is the part you should be able to reproduce on a whiteboard.

## What finished looks like

```
dune build && dune test
python3 scripts/exercise_diff.py
python3 scripts/diff_check.py
python3 scripts/planted_bugs.py
```

All four succeed, and the last one lists your bug as caught.

## If you get stuck

Say which step and what you tried, and ask for that step to be walked through in full. Getting stuck on step 3 for an evening teaches less than a full walkthrough of it followed by doing step 4 alone.

## Questions this prepares you for

**Add an operator to your language while I watch.**
You will have done it once, end to end.

**How do you know your implementation is right?**
An independent second implementation, random programs through both, tests whose expected values were worked out by hand, and a deliberate bug that the tests had to catch.

**Why does `diff` have the lag it has?**
Your answer from step 1, and the argument from step 8.
