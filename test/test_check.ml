(* Expect tests for the type checker. [check] prints the type of every
   declaration, or the first error. *)

open Hitherto

let check src =
  match Parse.program ~file:"t.hto" src with
  | Error (l, msg) -> Printf.printf "%s: error: %s\n" (Loc.to_string l) msg
  | Ok p -> (
      match Check.program p with
      | Ok checked -> print_string (Check.report checked)
      | Error (l, msg) -> Printf.printf "%s: error: %s\n" (Loc.to_string l) msg)

let read_file path =
  let ic = open_in_bin path in
  Fun.protect
    ~finally:(fun () -> close_in ic)
    (fun () -> really_input_string ic (in_channel_length ic))

(* Check an example program under its own file name and compare what
   the compiler says with the .expected file beside it, byte for byte. *)
let against_expected name =
  let src = read_file ("../examples/" ^ name ^ ".hto") in
  let want = read_file ("../examples/" ^ name ^ ".expected") in
  let got =
    match Parse.program ~file:(name ^ ".hto") src with
    | Error (l, msg) -> Printf.sprintf "%s: error: %s\n" (Loc.to_string l) msg
    | Ok p -> (
        match Check.program p with
        | Ok _ -> "accepted\n"
        | Error (l, msg) -> Printf.sprintf "%s: error: %s\n" (Loc.to_string l) msg)
  in
  if String.equal got want then Printf.printf "%s.hto is rejected exactly as %s.expected says\n" name name
  else Printf.printf "MISMATCH for %s\n--- got:\n%s--- expected:\n%s" name got want

(* Most tests start from the same two inputs. *)
let inputs = "input x : Stream[event, lag 0ms]\ninput late : Stream[bar 1s, lag 5ms]\n"

let%expect_test "inputs keep their declared types" =
  check (inputs ^ "input k : Num\ninput d : Duration\ninput early : Stream[event, lag -2ms]");
  [%expect {|
    input x : Stream[event, lag 0s]
    input late : Stream[bar 1s, lag 5ms]
    input k : Num
    input d : Duration
    input early : Stream[event, lag -2ms]
    |}]

let%expect_test "shift lowers the lag by its amount and keeps the grid" =
  check
    (inputs
   ^ "input slow : Stream[event, lag 5ms]\n\
      let a = shift(x, 1s)\nlet b = shift(slow, 5ms)\nlet c = shift(slow, 2ms)\n\
      let d = shift(shift(x, 1s), 250ms)\nlet e = shift(x, 0s)\nlet f = (shift((x), 1min))\n\
      let g = shift(late, 1s)\nlet h = shift(late, 0s)");
  [%expect {|
    input x : Stream[event, lag 0s]
    input late : Stream[bar 1s, lag 5ms]
    input slow : Stream[event, lag 5ms]
    let a : Stream[event, lag -1s]
    let b : Stream[event, lag 0s]
    let c : Stream[event, lag 3ms]
    let d : Stream[event, lag -1250ms]
    let e : Stream[event, lag 0s]
    let f : Stream[event, lag -1min]
    let g : Stream[bar 1s, lag -995ms]
    let h : Stream[bar 1s, lag 5ms]
    |}]

let%expect_test "a duration bound with let can be used as an amount" =
  check (inputs ^ "let w = 30s\nlet v = w\nlet a = shift(x, w)\nlet b = shift(x, v)");
  [%expect {|
    input x : Stream[event, lag 0s]
    input late : Stream[bar 1s, lag 5ms]
    let w : Duration
    let v : Duration
    let a : Stream[event, lag -30s]
    let b : Stream[event, lag -30s]
    |}]

let%expect_test "an amount must be known when the program is compiled" =
  check (inputs ^ "input d : Duration\nlet a = shift(x, d)");
  [%expect {| t.hto:4:18: error: the amount in `shift` must be known when the program is compiled, such as `5s` |}];
  check (inputs ^ "input d : Duration\nlet w = d\nlet a = shift(x, w)");
  [%expect {| t.hto:5:18: error: the amount in `shift` must be known when the program is compiled, such as `5s` |}]

let%expect_test "a feature needs a lag of zero or less" =
  check
    (inputs
   ^ "input slow : Stream[event, lag 5ms]\n\
      feature a = x\nfeature b = shift(x, 1s)\nfeature c = shift(slow, 5ms)\n\
      feature d = shift(late, 1s)");
  [%expect {|
    input x : Stream[event, lag 0s]
    input late : Stream[bar 1s, lag 5ms]
    input slow : Stream[event, lag 5ms]
    feature a : Stream[event, lag 0s]
    feature b : Stream[event, lag -1s]
    feature c : Stream[event, lag 0s]
    feature d : Stream[bar 1s, lag -995ms]
    |}];
  check (inputs ^ "feature a = late");
  [%expect {|
    t.hto:3:13: error: feature reads the future
      feature `a` has lag +5ms, and a feature needs a lag of zero or less
      cause : input `late` at 2:7 is declared with lag +5ms
      hint  : shift `late` back by 5ms or more, in whole bars of 1s
    |}];
  check "input slow : Stream[event, lag 5ms]\nfeature a = shift(slow, 4ms)";
  [%expect {|
    t.hto:2:13: error: feature reads the future
      feature `a` has lag +1ms, and a feature needs a lag of zero or less
      cause : input `slow` at 1:7 is declared with lag +5ms
      hint  : shift `slow` back by 5ms or more
    |}];
  check "input x : Stream[event, lag 1ns]\nfeature a = x";
  [%expect {|
    t.hto:2:13: error: feature reads the future
      feature `a` has lag +1ns, and a feature needs a lag of zero or less
      cause : input `x` at 1:7 is declared with lag +1ns
      hint  : shift `x` back by 1ns or more
    |}]

let%expect_test "a label may look ahead" =
  check (inputs ^ "label a = late\nlabel b = x");
  [%expect {|
    input x : Stream[event, lag 0s]
    input late : Stream[bar 1s, lag 5ms]
    label a : Stream[bar 1s, lag 5ms]
    label b : Stream[event, lag 0s]
    |}]

let%expect_test "features and labels must be streams" =
  check "feature a = 1";
  [%expect {| t.hto:1:13: error: a feature must be a stream or a panel, but this is a Num |}];
  check "label a = 5s";
  [%expect {| t.hto:1:11: error: a label must be a stream or a panel, but this is a Duration |}];
  check "input k : Num\nfeature a = k";
  [%expect {| t.hto:2:13: error: a feature must be a stream or a panel, but this is a Num |}]

let%expect_test "a name must be defined before it is used, and only once" =
  check "let a = nope";
  [%expect {| t.hto:1:9: error: unknown name `nope` |}];
  check (inputs ^ "let a = shift(b, 1s)\nlet b = x");
  [%expect {| t.hto:3:15: error: unknown name `b` |}];
  check (inputs ^ "let x = late");
  [%expect {| t.hto:3:5: error: `x` is already defined at 1:7 |}];
  check (inputs ^ "feature f = x\nlabel f = x");
  [%expect {| t.hto:4:7: error: `f` is already defined at 3:9 |}];
  check (inputs ^ "let a = a");
  [%expect {| t.hto:3:9: error: unknown name `a` |}];
  check (inputs ^ "let a = trailing");
  [%expect {| t.hto:3:9: error: unknown name `trailing` |}]

let%expect_test "features and labels can be used by later declarations" =
  check (inputs ^ "feature f = x\nlabel y = late\nlet a = shift(f, 1s)\nlet b = shift(y, 1s)");
  [%expect {|
    input x : Stream[event, lag 0s]
    input late : Stream[bar 1s, lag 5ms]
    feature f : Stream[event, lag 0s]
    label y : Stream[bar 1s, lag 5ms]
    let a : Stream[event, lag -1s]
    let b : Stream[bar 1s, lag -995ms]
    |}]

let%expect_test "an annotation that agrees is accepted" =
  check
    (inputs
   ^ "let a : Stream[event, lag 0ms] = x\nlet b : Stream[bar 1s, lag 5ms] = late\n\
      let k : Num = 1\nlet w : Duration = 5s\nlet c = shift(x, w)");
  [%expect {|
    input x : Stream[event, lag 0s]
    input late : Stream[bar 1s, lag 5ms]
    let a : Stream[event, lag 0s]
    let b : Stream[bar 1s, lag 5ms]
    let k : Num
    let w : Duration
    let c : Stream[event, lag -5s]
    |}]

let%expect_test "an annotation may state a later lag, and the stated lag is then used" =
  check (inputs ^ "let a : Stream[event, lag 5ms] = x\nlet b = shift(a, 1ms)");
  [%expect {|
    input x : Stream[event, lag 0s]
    input late : Stream[bar 1s, lag 5ms]
    let a : Stream[event, lag 5ms]
    let b : Stream[event, lag 4ms]
    |}];
  check (inputs ^ "let a : Stream[event, lag 5ms] = x\nfeature f = a");
  [%expect {|
    t.hto:4:13: error: feature reads the future
      feature `f` has lag +5ms, and a feature needs a lag of zero or less
      cause : `a` at 3:5 is declared with lag +5ms
      hint  : the value has lag 0s, so declare that or leave the annotation off
    |}]

let%expect_test "an annotation cannot lower a lag" =
  check (inputs ^ "let a : Stream[bar 1s, lag 0ms] = late");
  [%expect {|
    t.hto:3:9: error: an annotation cannot lower a lag
      `a` is declared with lag 0s, but its value has lag +5ms
      cause : input `late` at 2:7 is declared with lag +5ms
      hint  : declare `a` with lag 5ms or later, or leave the annotation off
    |}];
  check (inputs ^ "let a : Stream[event, lag -1ms] = x");
  [%expect {|
    t.hto:3:9: error: an annotation cannot lower a lag
      `a` is declared with lag -1ms, but its value has lag 0s
      hint  : declare `a` with lag 0s or later, or leave the annotation off
    |}];
  check (inputs ^ "let a : Stream[bar 1s, lag 4ms] = late\nfeature f = shift(a, 4ms)");
  [%expect {|
    t.hto:3:9: error: an annotation cannot lower a lag
      `a` is declared with lag +4ms, but its value has lag +5ms
      cause : input `late` at 2:7 is declared with lag +5ms
      hint  : declare `a` with lag 5ms or later, or leave the annotation off
    |}]

let%expect_test "an annotation must match the kind and the grid" =
  check (inputs ^ "let a : Stream[bar 1s, lag 0ms] = x");
  [%expect {| t.hto:3:9: error: `a` is declared on grid `bar 1s`, but its value is on grid `event` |}];
  check (inputs ^ "let a : Stream[bar 60s, lag 5ms] = late");
  [%expect {| t.hto:3:9: error: `a` is declared on grid `bar 1min`, but its value is on grid `bar 1s` |}];
  check (inputs ^ "let a : Num = x");
  [%expect {| t.hto:3:9: error: `a` is declared as a Num, but its value is a stream |}];
  check "let a : Stream[event, lag 0ms] = 1";
  [%expect {| t.hto:1:9: error: `a` is declared as a stream, but its value is a Num |}];
  check "let a : Num = 5s";
  [%expect {| t.hto:1:9: error: `a` is declared as a Num, but its value is a Duration |}];
  check "let a : Duration = 1";
  [%expect {| t.hto:1:9: error: `a` is declared as a Duration, but its value is a Num |}]

let%expect_test "shift checks its arguments" =
  check (inputs ^ "let a = shift(x)");
  [%expect {| t.hto:3:9: error: `shift` takes 2 arguments (a stream and a duration), but got 1 |}];
  check (inputs ^ "let a = shift(x, 1s, 2s)");
  [%expect {| t.hto:3:9: error: `shift` takes 2 arguments (a stream and a duration), but got 3 |}];
  check (inputs ^ "let a = shift()");
  [%expect {| t.hto:3:9: error: `shift` takes 2 arguments (a stream and a duration), but got 0 |}];
  check (inputs ^ "let a = shift(1, 1s)");
  [%expect {| t.hto:3:15: error: the first argument of `shift` must be a stream, a panel or a universe, but this is a Num |}];
  check (inputs ^ "let a = shift(5s, 1s)");
  [%expect {| t.hto:3:15: error: the first argument of `shift` must be a stream, a panel or a universe, but this is a Duration |}];
  check (inputs ^ "let a = shift(x, 1)");
  [%expect {| t.hto:3:18: error: the second argument of `shift` must be a duration, but this is a Num |}];
  check (inputs ^ "let a = shift(x, late)");
  [%expect {| t.hto:3:18: error: the second argument of `shift` must be a duration, but this is a stream |}]

let%expect_test "the first problem in reading order is the one reported" =
  check (inputs ^ "let a = shift(nope, also_nope)");
  [%expect {| t.hto:3:15: error: unknown name `nope` |}];
  check (inputs ^ "let a = shift(1, also_nope)");
  [%expect {| t.hto:3:18: error: unknown name `also_nope` |}];
  check (inputs ^ "let a = shift(shift(x), nope)");
  [%expect {| t.hto:3:15: error: `shift` takes 2 arguments (a stream and a duration), but got 1 |}]

let%expect_test "a lag that leaves the 64-bit range is clamped, never wrapped" =
  check
    "input x : Stream[event, lag -9223372036s]\n\
     let a = shift(x, 9223372036s)\nlet b = shift(a, 9223372036s)\nfeature f = b";
  [%expect {|
    input x : Stream[event, lag -9223372036s]
    let a : Stream[event, lag -9223372036854775808ns]
    let b : Stream[event, lag -9223372036854775808ns]
    feature f : Stream[event, lag -9223372036854775808ns]
    |}]

let%expect_test "arithmetic on numbers and on a stream with a number" =
  check
    (inputs
   ^ "let k = 1 + 2 * 3\nlet m = -k / 4\nlet a = x * 2\nlet b = 1 - late\nlet c = -late\n\
      let d = (x + k) / m");
  [%expect {|
    input x : Stream[event, lag 0s]
    input late : Stream[bar 1s, lag 5ms]
    let k : Num
    let m : Num
    let a : Stream[event, lag 0s]
    let b : Stream[bar 1s, lag 5ms]
    let c : Stream[bar 1s, lag 5ms]
    let d : Stream[event, lag 0s]
    |}]

let%expect_test "two streams combine to the later lag" =
  check
    ("input now : Stream[bar 1s, lag 0ms]\ninput late : Stream[bar 1s, lag 5ms]\n\
      input early : Stream[bar 1s, lag -2s]\n"
   ^ "let a = now + late\nlet b = late - now\nlet c = now * early\nlet d = early / early\n\
      let e = now + early + late\nlet f = shift(late, 1s) + now");
  [%expect {|
    input now : Stream[bar 1s, lag 0s]
    input late : Stream[bar 1s, lag 5ms]
    input early : Stream[bar 1s, lag -2s]
    let a : Stream[bar 1s, lag 5ms]
    let b : Stream[bar 1s, lag 5ms]
    let c : Stream[bar 1s, lag 0s]
    let d : Stream[bar 1s, lag -2s]
    let e : Stream[bar 1s, lag 5ms]
    let f : Stream[bar 1s, lag 0s]
    |}]

let%expect_test "two streams must be on the same grid" =
  check (inputs ^ "let a = x + late");
  [%expect {| t.hto:3:9: error: the two sides of `+` are on different grids, `event` and `bar 1s`: bring them to one grid with `bar` or `asof` first |}];
  check "input p : Stream[bar 1s, lag 0ms]\ninput q : Stream[bar 1min, lag 0ms]\nlet a = (p / q)";
  [%expect {| t.hto:3:9: error: the two sides of `/` are on different grids, `bar 1s` and `bar 1min`: bring them to one grid with `bar` or `asof` first |}];
  check (inputs ^ "let a = late - x");
  [%expect {| t.hto:3:9: error: the two sides of `-` are on different grids, `bar 1s` and `event`: bring them to one grid with `bar` or `asof` first |}];
  check (inputs ^ "let a = x * late");
  [%expect {| t.hto:3:9: error: the two sides of `*` are on different grids, `event` and `bar 1s`: bring them to one grid with `bar` or `asof` first |}];
  check "input p : Stream[bar 60s, lag 0ms]\ninput q : Stream[bar 1min, lag 0ms]\nlet a = p / q";
  [%expect {|
    input p : Stream[bar 1min, lag 0s]
    input q : Stream[bar 1min, lag 0s]
    let a : Stream[bar 1min, lag 0s]
    |}]

let%expect_test "a duration is not a number" =
  check (inputs ^ "let a = x + 5s");
  [%expect {| t.hto:3:13: error: a Duration cannot be used in arithmetic |}];
  check (inputs ^ "let a = 5s * x");
  [%expect {| t.hto:3:9: error: a Duration cannot be used in arithmetic |}];
  check "let w = 1s + 1s";
  [%expect {| t.hto:1:9: error: a Duration cannot be used in arithmetic |}];
  check "let w = -5s";
  [%expect {| t.hto:1:10: error: a Duration cannot be used in arithmetic |}];
  check (inputs ^ "let w = 30s\nlet a = shift(x, w * 2)");
  [%expect {| t.hto:4:18: error: a Duration cannot be used in arithmetic |}]

let%expect_test "lead raises the lag by its amount and keeps the grid" =
  check
    (inputs
   ^ "let a = lead(x, 5s)\nlet b = lead(late, 1s)\nlet c = shift(lead(x, 5s), 5s)\n\
      let d = lead(shift(x, 5s), 2s)\nlet e = lead(x, 0s)");
  [%expect {|
    input x : Stream[event, lag 0s]
    input late : Stream[bar 1s, lag 5ms]
    let a : Stream[event, lag 5s]
    let b : Stream[bar 1s, lag 1005ms]
    let c : Stream[event, lag 0s]
    let d : Stream[event, lag -3s]
    let e : Stream[event, lag 0s]
    |}]

let%expect_test "a value that was led is not a feature until it is shifted back" =
  check (inputs ^ "feature f = lead(x, 5s)");
  [%expect {|
    t.hto:3:13: error: feature reads the future
      feature `f` has lag +5s, and a feature needs a lag of zero or less
      cause : lead(..., 5s) at 3:13 adds +5s
      hint  : shift the result back by 5s, or make this a `label`
    |}];
  check (inputs ^ "feature f = shift(lead(x, 5s), 4s)");
  [%expect {|
    t.hto:3:13: error: feature reads the future
      feature `f` has lag +1s, and a feature needs a lag of zero or less
      cause : lead(..., 5s) at 3:19 adds +5s
      hint  : shift the result back by 5s, or make this a `label`
    |}];
  check (inputs ^ "feature f = shift(lead(x, 5s), 5s)\nlabel y = lead(x, 5s)");
  [%expect {|
    input x : Stream[event, lag 0s]
    input late : Stream[bar 1s, lag 5ms]
    feature f : Stream[event, lag 0s]
    label y : Stream[event, lag 5s]
    |}]

let%expect_test "a trailing window keeps the lag" =
  check
    (inputs
   ^ "let a = rolling(x, 10s, trailing, mean)\nlet b = rolling(late, 1min, trailing, std)\n\
      feature f = rolling(x, 30s, trailing, sum)");
  [%expect {|
    input x : Stream[event, lag 0s]
    input late : Stream[bar 1s, lag 5ms]
    let a : Stream[event, lag 0s]
    let b : Stream[bar 1s, lag 5ms]
    feature f : Stream[event, lag 0s]
    |}]

let%expect_test "a centred window adds half its length, rounded up" =
  check
    (inputs
   ^ "let a = rolling(x, 10s, centred, mean)\nlet b = rolling(late, 2s, centred, max)\n\
      let c = rolling(x, 3ns, centred, sum)\nlet d = rolling(x, 1ns, centred, sum)");
  [%expect {|
    input x : Stream[event, lag 0s]
    input late : Stream[bar 1s, lag 5ms]
    let a : Stream[event, lag 5s]
    let b : Stream[bar 1s, lag 1005ms]
    let c : Stream[event, lag 2ns]
    let d : Stream[event, lag 1ns]
    |}]

let%expect_test "shifting back by half the window makes a centred window safe" =
  check (inputs ^ "feature f = rolling(shift(x, 5s), 10s, centred, mean)");
  [%expect {|
    input x : Stream[event, lag 0s]
    input late : Stream[bar 1s, lag 5ms]
    feature f : Stream[event, lag 0s]
    |}];
  check (inputs ^ "feature f = rolling(shift(x, 4s), 10s, centred, mean)");
  [%expect {|
    t.hto:3:13: error: feature reads the future
      feature `f` has lag +1s, and a feature needs a lag of zero or less
      cause : rolling(..., 10s, centred, ...) at 3:13 adds +5s
      hint  : use `trailing`, or shift the input back by 5s
    |}];
  check (inputs ^ "feature f = shift(rolling(x, 10s, centred, mean), 5s)");
  [%expect {|
    input x : Stream[event, lag 0s]
    input late : Stream[bar 1s, lag 5ms]
    feature f : Stream[event, lag 0s]
    |}]

let%expect_test "rolling checks its arguments" =
  check (inputs ^ "let a = rolling(x, 10s, trailing)");
  [%expect {| t.hto:3:9: error: `rolling` takes 4 or 5 arguments (a stream, a window, a window mode, an aggregation and an optional minimum count), but got 3 |}];
  check (inputs ^ "let a = rolling(1, 10s, trailing, mean)");
  [%expect {| t.hto:3:17: error: the first argument of `rolling` must be a stream or a panel, but this is a Num |}];
  check (inputs ^ "let a = rolling(x, x, trailing, mean)");
  [%expect {| t.hto:3:20: error: the second argument of `rolling` must be a duration, but this is a stream |}];
  check (inputs ^ "input d : Duration\nlet a = rolling(x, d, trailing, mean)");
  [%expect {| t.hto:4:20: error: the window in `rolling` must be known when the program is compiled, such as `5s` |}];
  check (inputs ^ "let a = rolling(x, 0s, trailing, mean)");
  [%expect {| t.hto:3:20: error: the window in `rolling` must be longer than zero |}];
  check (inputs ^ "let a = rolling(x, 10s, centered, mean)");
  [%expect {| t.hto:3:25: error: `centered` is not a window mode: use `trailing` or `centred` |}];
  check (inputs ^ "let a = rolling(x, 10s, 5s, mean)");
  [%expect {| t.hto:3:25: error: the third argument of `rolling` must be a window mode: `trailing` or `centred` |}];
  check (inputs ^ "let a = rolling(x, 10s, trailing, median)");
  [%expect {| t.hto:3:35: error: `median` is not an aggregation: use `sum`, `mean`, `std`, `min`, `max`, `first`, `last` or `count` |}];
  check (inputs ^ "let a = rolling(x, 10s, trailing, mean(x))");
  [%expect {| t.hto:3:35: error: the fourth argument of `rolling` must be an aggregation: `sum`, `mean`, `std`, `min`, `max`, `first`, `last` or `count` |}]

let%expect_test "bar moves a stream onto a bar grid and keeps the lag" =
  check
    (inputs
   ^ "let a = bar(x, 1s, last)\nlet b = bar(x, 1min, sum, at_end)\nlet c = bar(late, 5s, mean)\n\
      let d = bar(late, 1s, first)\nlet e = bar(bar(x, 500ms, sum), 1s, sum)\nlet w = 60s\n\
      let f = bar(x, w, count)");
  [%expect {|
    input x : Stream[event, lag 0s]
    input late : Stream[bar 1s, lag 5ms]
    let a : Stream[bar 1s, lag 0s]
    let b : Stream[bar 1min, lag 0s]
    let c : Stream[bar 5s, lag 5ms]
    let d : Stream[bar 1s, lag 5ms]
    let e : Stream[bar 1s, lag 0s]
    let w : Duration
    let f : Stream[bar 1min, lag 0s]
    |}]

let%expect_test "a bar stamped with its start time is known one bar late" =
  check
    (inputs
   ^ "let a = bar(x, 1s, last, at_start)\nlet b = bar(late, 5s, last, at_start)\n\
      let c = shift(a, 1s)\nfeature f = c");
  [%expect {|
    input x : Stream[event, lag 0s]
    input late : Stream[bar 1s, lag 5ms]
    let a : Stream[bar 1s, lag 1s]
    let b : Stream[bar 5s, lag 5005ms]
    let c : Stream[bar 1s, lag 0s]
    feature f : Stream[bar 1s, lag 0s]
    |}];
  check (inputs ^ "feature f = bar(x, 1s, last, at_start)");
  [%expect {|
    t.hto:3:13: error: feature reads the future
      feature `f` has lag +1s, and a feature needs a lag of zero or less
      cause : bar(..., 1s, ..., at_start) at 3:13 adds +1s
      hint  : stamp bars at their end time, which is the default here
    |}]

let%expect_test "bars can only be regrouped into whole multiples" =
  check (inputs ^ "let a = bar(late, 1500ms, sum)");
  [%expect {| t.hto:3:19: error: rows on grid `bar 1s` cannot be grouped into bars of 1500ms: the new width must be a whole number of the old bars |}];
  check (inputs ^ "let a = bar(late, 500ms, sum)");
  [%expect {| t.hto:3:19: error: rows on grid `bar 1s` cannot be grouped into bars of 500ms: the new width must be a whole number of the old bars |}];
  check (inputs ^ "let a = bar(bar(x, 2s, sum), 3s, sum)");
  [%expect {| t.hto:3:30: error: rows on grid `bar 2s` cannot be grouped into bars of 3s: the new width must be a whole number of the old bars |}]

let%expect_test "a bar grid needs a width" =
  check (inputs ^ "let a = bar(x, 0s, sum)");
  [%expect {| t.hto:3:16: error: the width in `bar` must be longer than zero |}];
  check "input x : Stream[bar 0s, lag 0ms]";
  [%expect {| t.hto:1:11: error: a bar grid needs a width longer than zero |}];
  check (inputs ^ "let a : Stream[bar 0ms, lag 0ms] = x");
  [%expect {| t.hto:3:9: error: a bar grid needs a width longer than zero |}]

let%expect_test "bar checks its arguments" =
  check (inputs ^ "let a = bar(x, 1s)");
  [%expect {| t.hto:3:9: error: `bar` takes 3 or 4 arguments (a stream, a width, an aggregation and an optional bar stamp), but got 2 |}];
  check (inputs ^ "let a = bar(x, 1s, sum, at_start, 1)");
  [%expect {| t.hto:3:9: error: `bar` takes 3 or 4 arguments (a stream, a width, an aggregation and an optional bar stamp), but got 5 |}];
  check (inputs ^ "let a = bar(5s, 1s, sum)");
  [%expect {| t.hto:3:13: error: the first argument of `bar` must be a stream or a panel, but this is a Duration |}];
  check (inputs ^ "let a = bar(x, 1, sum)");
  [%expect {| t.hto:3:16: error: the second argument of `bar` must be a duration, but this is a Num |}];
  check (inputs ^ "input d : Duration\nlet a = bar(x, d, sum)");
  [%expect {| t.hto:4:16: error: the width in `bar` must be known when the program is compiled, such as `5s` |}];
  check (inputs ^ "let a = bar(x, 1s, total)");
  [%expect {| t.hto:3:20: error: `total` is not an aggregation: use `sum`, `mean`, `std`, `min`, `max`, `first`, `last` or `count` |}];
  check (inputs ^ "let a = bar(x, 1s, 2)");
  [%expect {| t.hto:3:20: error: the third argument of `bar` must be an aggregation: `sum`, `mean`, `std`, `min`, `max`, `first`, `last` or `count` |}];
  check (inputs ^ "let a = bar(x, 1s, sum, at_begin)");
  [%expect {| t.hto:3:25: error: `at_begin` is not a bar stamp: use `at_end` or `at_start` |}];
  check (inputs ^ "let a = bar(x, 1s, sum, 1s)");
  [%expect {| t.hto:3:25: error: the fourth argument of `bar` must be a bar stamp: `at_end` or `at_start` |}]

let%expect_test "mode words are read as words and never looked up" =
  check
    (inputs
   ^ "let sum = late\nlet trailing = 5s\nlet a = bar(x, 1s, sum)\n\
      let b = rolling(x, trailing, trailing, sum)\nlet c = (bar(x, 1s, (last), (at_start)))");
  [%expect {|
    input x : Stream[event, lag 0s]
    input late : Stream[bar 1s, lag 5ms]
    let sum : Stream[bar 1s, lag 5ms]
    let trailing : Duration
    let a : Stream[bar 1s, lag 0s]
    let b : Stream[event, lag 0s]
    let c : Stream[bar 1s, lag 1s]
    |}];
  check (inputs ^ "let a = mean");
  [%expect {| t.hto:3:9: error: unknown name `mean` |}]

let%expect_test "the first problem in reading order, for every function" =
  check (inputs ^ "let a = rolling(nope, also_nope, wrong, wrong)");
  [%expect {| t.hto:3:17: error: unknown name `nope` |}];
  check (inputs ^ "let a = rolling(1, also_nope, wrong, wrong)");
  [%expect {| t.hto:3:20: error: unknown name `also_nope` |}];
  check (inputs ^ "let a = rolling(1, 0s, wrong, wrong)");
  [%expect {| t.hto:3:17: error: the first argument of `rolling` must be a stream or a panel, but this is a Num |}];
  check (inputs ^ "let a = rolling(x, 0s, wrong, wrong)");
  [%expect {| t.hto:3:20: error: the window in `rolling` must be longer than zero |}];
  check (inputs ^ "let a = rolling(x, 1s, wrong, wrong)");
  [%expect {| t.hto:3:24: error: `wrong` is not a window mode: use `trailing` or `centred` |}];
  check (inputs ^ "let a = bar(late, 1500ms, wrong, wrong)");
  [%expect {| t.hto:3:19: error: rows on grid `bar 1s` cannot be grouped into bars of 1500ms: the new width must be a whole number of the old bars |}];
  check (inputs ^ "let a = bar(late, 2s, wrong, wrong)");
  [%expect {| t.hto:3:23: error: `wrong` is not an aggregation: use `sum`, `mean`, `std`, `min`, `max`, `first`, `last` or `count` |}];
  check (inputs ^ "let a = lead(1, x)");
  [%expect {| t.hto:3:14: error: the first argument of `lead` must be a stream, a panel or a universe, but this is a Num |}];
  check (inputs ^ "let a = nope + also_nope");
  [%expect {| t.hto:3:9: error: unknown name `nope` |}];
  check (inputs ^ "let a = 5s + also_nope");
  [%expect {| t.hto:3:14: error: unknown name `also_nope` |}];
  check (inputs ^ "let a = 5s + 1s");
  [%expect {| t.hto:3:9: error: a Duration cannot be used in arithmetic |}];
  check (inputs ^ "let a = x + 1s + late");
  [%expect {| t.hto:3:13: error: a Duration cannot be used in arithmetic |}]

let%expect_test "the checker follows the data, not the arithmetic" =
  (* This is always zero, and it is still rejected: the checker tracks
     which data can reach a value, not what the arithmetic does with it. *)
  check (inputs ^ "feature f = lead(x, 5s) - lead(x, 5s)");
  [%expect {|
    t.hto:3:13: error: feature reads the future
      feature `f` has lag +5s, and a feature needs a lag of zero or less
      cause : lead(..., 5s) at 3:13 adds +5s
      hint  : shift the result back by 5s, or make this a `label`
      cause : lead(..., 5s) at 3:27 adds +5s
      hint  : shift the result back by 5s, or make this a `label`
    |}];
  check (inputs ^ "feature f = lead(x, 5s) * 0");
  [%expect {|
    t.hto:3:13: error: feature reads the future
      feature `f` has lag +5s, and a feature needs a lag of zero or less
      cause : lead(..., 5s) at 3:13 adds +5s
      hint  : shift the result back by 5s, or make this a `label`
    |}]

let%expect_test "a label used inside a feature is rejected with no extra rule" =
  check (inputs ^ "label y = lead(x, 5s) / x - 1\nfeature cheat = y * 2");
  [%expect {|
    t.hto:4:17: error: feature reads the future
      feature `cheat` has lag +5s, and a feature needs a lag of zero or less
      cause : lead(..., 5s) at 3:11 adds +5s
      hint  : shift the result back by 5s, or make this a `label`
    |}];
  check (inputs ^ "label y = lead(x, 5s) / x - 1\nfeature fine = shift(y, 5s) * 2");
  [%expect {|
    input x : Stream[event, lag 0s]
    input late : Stream[bar 1s, lag 5ms]
    label y : Stream[event, lag 5s]
    feature fine : Stream[event, lag 0s]
    |}]

let%expect_test "a lag pushed past the 64-bit range becomes future" =
  check
    "input x : Stream[event, lag 9223372036s]\ninput z : Stream[event, lag 0ms]\n\
     let a = lead(x, 9223372036s)\nlet b = shift(a, 9223372036s)\n\
     let c = rolling(z, 9223372036s, centred, sum)\nlet d = rolling(c, 9223372036s, centred, sum)\n\
     let e = rolling(d, 9223372036s, centred, sum)\nlet f = e + z\n\
     let g = bar(x, 9223372036s, last, at_start)\nlabel y = b";
  [%expect {|
    input x : Stream[event, lag 9223372036s]
    input z : Stream[event, lag 0s]
    let a : Stream[event, lag future]
    let b : Stream[event, lag future]
    let c : Stream[event, lag 4611686018s]
    let d : Stream[event, lag 9223372036s]
    let e : Stream[event, lag future]
    let f : Stream[event, lag future]
    let g : Stream[bar 9223372036s, lag future]
    label y : Stream[event, lag future]
    |}];
  check "input x : Stream[event, lag 9223372036s]\nfeature f = shift(lead(x, 9223372036s), 9223372036s)";
  [%expect {|
    t.hto:2:13: error: feature reads the future
      feature `f` has lag `future`, and a feature needs a lag of zero or less
      cause : input `x` at 1:7 is declared with lag +9223372036s
      hint  : shift `x` back by 9223372036s or more
      cause : lead(..., 9223372036s) at 2:19 adds +9223372036s
      hint  : shift the result back by 9223372036s, or make this a `label`
    |}]

let%expect_test "asof reads the latest row of the second stream, on the grid of the first" =
  check
    (inputs
   ^ "input early : Stream[event, lag -2s]\n\
      let a = asof(x, late)\nlet b = asof(late, x)\nlet c = asof(x, early)\nlet d = asof(early, early)\n\
      let e = asof(late, x, backward)\nlet f = asof(x, x)");
  [%expect {|
    input x : Stream[event, lag 0s]
    input late : Stream[bar 1s, lag 5ms]
    input early : Stream[event, lag -2s]
    let a : Stream[event, lag 5ms]
    let b : Stream[bar 1s, lag 5ms]
    let c : Stream[event, lag 0s]
    let d : Stream[event, lag -2s]
    let e : Stream[bar 1s, lag 5ms]
    let f : Stream[event, lag 0s]
    |}]

let%expect_test "asof brings two grids together" =
  check (inputs ^ "let ticks_at_bars = asof(late, x)\nlet a = late * ticks_at_bars");
  [%expect {|
    input x : Stream[event, lag 0s]
    input late : Stream[bar 1s, lag 5ms]
    let ticks_at_bars : Stream[bar 1s, lag 5ms]
    let a : Stream[bar 1s, lag 5ms]
    |}];
  check (inputs ^ "let a = late * x");
  [%expect {| t.hto:3:9: error: the two sides of `*` are on different grids, `bar 1s` and `event`: bring them to one grid with `bar` or `asof` first |}];
  check (inputs ^ "let bars_at_ticks = asof(x, late)\nfeature f = shift(x - bars_at_ticks, 5ms)");
  [%expect {|
    input x : Stream[event, lag 0s]
    input late : Stream[bar 1s, lag 5ms]
    let bars_at_ticks : Stream[event, lag 5ms]
    feature f : Stream[event, lag 0s]
    |}]

let%expect_test "a forward asof has no finite lag" =
  check
    (inputs
   ^ "let a = asof(x, late, forward)\nlet b = asof(late, x, forward)\nlet c = shift(a, 5min)\n\
      let d = a + x\nlabel y = a");
  [%expect {|
    input x : Stream[event, lag 0s]
    input late : Stream[bar 1s, lag 5ms]
    let a : Stream[event, lag future]
    let b : Stream[bar 1s, lag future]
    let c : Stream[event, lag future]
    let d : Stream[event, lag future]
    label y : Stream[event, lag future]
    |}];
  check (inputs ^ "feature f = asof(x, x, forward)");
  [%expect {|
    t.hto:3:13: error: feature reads the future
      feature `f` has lag `future`, and a feature needs a lag of zero or less
      cause : asof(..., forward) at 3:13 reads the next row, however far ahead
      hint  : use `backward`, which is the default here
    |}];
  check (inputs ^ "feature f = shift(asof(x, x, forward), 1min)");
  [%expect {|
    t.hto:3:13: error: feature reads the future
      feature `f` has lag `future`, and a feature needs a lag of zero or less
      cause : asof(..., forward) at 3:19 reads the next row, however far ahead
      hint  : use `backward`, which is the default here
    |}]

let%expect_test "asof checks its arguments" =
  check (inputs ^ "let a = asof(x)");
  [%expect {| t.hto:3:9: error: `asof` takes 2 or 3 arguments (two streams and an optional direction), but got 1 |}];
  check (inputs ^ "let a = asof(x, late, forward, 1)");
  [%expect {| t.hto:3:9: error: `asof` takes 2 or 3 arguments (two streams and an optional direction), but got 4 |}];
  check (inputs ^ "let a = asof(1, x)");
  [%expect {| t.hto:3:14: error: the first argument of `asof` must be a stream or a panel, but this is a Num |}];
  check (inputs ^ "let a = asof(x, 5s)");
  [%expect {| t.hto:3:17: error: the second argument of `asof` must be a stream or a panel, but this is a Duration |}];
  check (inputs ^ "let a = asof(x, late, forwards)");
  [%expect {| t.hto:3:23: error: `forwards` is not a direction: use `backward` or `forward` |}];
  check (inputs ^ "let a = asof(x, late, 1s)");
  [%expect {| t.hto:3:23: error: the third argument of `asof` must be a direction: `backward` or `forward` |}];
  check (inputs ^ "let a = asof(nope, also_nope, wrong)");
  [%expect {| t.hto:3:14: error: unknown name `nope` |}];
  check (inputs ^ "let a = asof(x, 1, wrong)");
  [%expect {| t.hto:3:17: error: the second argument of `asof` must be a stream or a panel, but this is a Num |}]

let%expect_test "on a bar grid, a shift or a lead moves by whole bars" =
  check
    (inputs
   ^ "let a = shift(late, 1s)\nlet b = shift(late, 1min)\nlet c = lead(late, 5s)\n\
      let d = shift(late, 0s)\nlet e = shift(bar(x, 500ms, last), 1500ms)");
  [%expect {|
    input x : Stream[event, lag 0s]
    input late : Stream[bar 1s, lag 5ms]
    let a : Stream[bar 1s, lag -995ms]
    let b : Stream[bar 1s, lag -59995ms]
    let c : Stream[bar 1s, lag 5005ms]
    let d : Stream[bar 1s, lag 5ms]
    let e : Stream[bar 500ms, lag -1500ms]
    |}];
  check (inputs ^ "let a = shift(late, 5ms)");
  [%expect {| t.hto:3:21: error: on grid `bar 1s`, the amount in `shift` must be a whole number of bars, but 5ms is not |}];
  check (inputs ^ "let a = lead(late, 1500ms)");
  [%expect {| t.hto:3:20: error: on grid `bar 1s`, the amount in `lead` must be a whole number of bars, but 1500ms is not |}];
  check (inputs ^ "let a = shift(bar(x, 1min, last), 30s)");
  [%expect {| t.hto:3:35: error: on grid `bar 1min`, the amount in `shift` must be a whole number of bars, but 30s is not |}];
  check (inputs ^ "let w = 250ms\nlet a = shift(late, w)");
  [%expect {| t.hto:4:21: error: on grid `bar 1s`, the amount in `shift` must be a whole number of bars, but 250ms is not |}]

let%expect_test "on a bar grid, a window is a whole number of bars" =
  check
    (inputs
   ^ "let a = rolling(late, 1s, trailing, sum)\nlet b = rolling(late, 1min, trailing, mean)\n\
      let c = rolling(late, 3s, centred, mean)\nlet d = rolling(late, 1s, centred, mean)");
  [%expect {|
    input x : Stream[event, lag 0s]
    input late : Stream[bar 1s, lag 5ms]
    let a : Stream[bar 1s, lag 5ms]
    let b : Stream[bar 1s, lag 5ms]
    let c : Stream[bar 1s, lag 1005ms]
    let d : Stream[bar 1s, lag 5ms]
    |}];
  check (inputs ^ "let a = rolling(late, 1500ms, trailing, sum)");
  [%expect {| t.hto:3:23: error: on grid `bar 1s`, the window in `rolling` must be a whole number of bars, but 1500ms is not |}];
  check (inputs ^ "let a = rolling(bar(x, 1min, last), 90s, centred, sum)");
  [%expect {| t.hto:3:37: error: on grid `bar 1min`, the window in `rolling` must be a whole number of bars, but 90s is not |}];
  check (inputs ^ "let a = rolling(late, 0s, trailing, sum)");
  [%expect {| t.hto:3:23: error: the window in `rolling` must be longer than zero |}]

let%expect_test "a centred window on a bar grid reaches whole bars ahead" =
  check
    ("input now : Stream[bar 1s, lag 0ms]\ninput m : Stream[bar 1min, lag 0ms]\n"
   ^ "let a = rolling(now, 1s, centred, mean)\nlet b = rolling(now, 2s, centred, mean)\n\
      let c = rolling(now, 3s, centred, mean)\nlet d = rolling(now, 10s, centred, mean)\n\
      let e = rolling(m, 5min, centred, mean)\nfeature f = rolling(shift(now, 1s), 3s, centred, mean)");
  [%expect {|
    input now : Stream[bar 1s, lag 0s]
    input m : Stream[bar 1min, lag 0s]
    let a : Stream[bar 1s, lag 0s]
    let b : Stream[bar 1s, lag 1s]
    let c : Stream[bar 1s, lag 1s]
    let d : Stream[bar 1s, lag 5s]
    let e : Stream[bar 1min, lag 2min]
    feature f : Stream[bar 1s, lag 0s]
    |}];
  check "input now : Stream[bar 1s, lag 0ms]\nfeature f = rolling(shift(now, 1s), 4s, centred, mean)";
  [%expect {|
    t.hto:2:13: error: feature reads the future
      feature `f` has lag +1s, and a feature needs a lag of zero or less
      cause : rolling(..., 4s, centred, ...) at 2:13 adds +2s
      hint  : use `trailing`, or shift the input back by 2s
    |}];
  check "input x : Stream[event, lag 0ms]\nfeature f = rolling(shift(x, 1s), 3s, centred, mean)";
  [%expect {|
    t.hto:2:13: error: feature reads the future
      feature `f` has lag +500ms, and a feature needs a lag of zero or less
      cause : rolling(..., 3s, centred, ...) at 2:13 adds +1500ms
      hint  : use `trailing`, or shift the input back by 1500ms
    |}]

let%expect_test "an event stream has no bars, so any amount is allowed" =
  check (inputs ^ "let a = shift(x, 1ns)\nlet b = lead(x, 7ms)\nlet c = rolling(x, 1500ms, trailing, sum)");
  [%expect {|
    input x : Stream[event, lag 0s]
    input late : Stream[bar 1s, lag 5ms]
    let a : Stream[event, lag -1ns]
    let b : Stream[event, lag 7ms]
    let c : Stream[event, lag 0s]
    |}]

let%expect_test "a late bar stream is repaired by shifting a whole bar" =
  check (inputs ^ "feature f = late");
  [%expect {|
    t.hto:3:13: error: feature reads the future
      feature `f` has lag +5ms, and a feature needs a lag of zero or less
      cause : input `late` at 2:7 is declared with lag +5ms
      hint  : shift `late` back by 5ms or more, in whole bars of 1s
    |}];
  check (inputs ^ "feature f = shift(late, 1s)");
  [%expect {|
    input x : Stream[event, lag 0s]
    input late : Stream[bar 1s, lag 5ms]
    feature f : Stream[bar 1s, lag -995ms]
    |}]

let%expect_test "an expanding zscore keeps the lag and a full-sample one is future" =
  check
    (inputs
   ^ "let a = zscore(x, expanding)\nlet b = zscore(late, expanding)\nlet c = zscore(x, full_sample)\n\
      let d = zscore(late, full_sample)\nlet e = shift(c, 5min)\nfeature f = zscore(x, expanding)\n\
      label y = c");
  [%expect {|
    input x : Stream[event, lag 0s]
    input late : Stream[bar 1s, lag 5ms]
    let a : Stream[event, lag 0s]
    let b : Stream[bar 1s, lag 5ms]
    let c : Stream[event, lag future]
    let d : Stream[bar 1s, lag future]
    let e : Stream[event, lag future]
    feature f : Stream[event, lag 0s]
    label y : Stream[event, lag future]
    |}];
  check (inputs ^ "feature f = zscore(x, full_sample)");
  [%expect {|
    t.hto:3:13: error: feature reads the future
      feature `f` has lag `future`, and a feature needs a lag of zero or less
      cause : zscore(..., full_sample) at 3:13 uses the whole sample
      hint  : use `expanding`
    |}];
  check (inputs ^ "feature f = shift(zscore(x, full_sample), 5min)");
  [%expect {|
    t.hto:3:13: error: feature reads the future
      feature `f` has lag `future`, and a feature needs a lag of zero or less
      cause : zscore(..., full_sample) at 3:19 uses the whole sample
      hint  : use `expanding`
    |}]

let%expect_test "zscore checks its arguments" =
  check (inputs ^ "let a = zscore(x)");
  [%expect {| t.hto:3:9: error: `zscore` takes 2 arguments (a stream and a zscore mode), but got 1 |}];
  check (inputs ^ "let a = zscore(x, expanding, 1)");
  [%expect {| t.hto:3:9: error: `zscore` takes 2 arguments (a stream and a zscore mode), but got 3 |}];
  check (inputs ^ "let a = zscore(1, expanding)");
  [%expect {| t.hto:3:16: error: the first argument of `zscore` must be a stream or a panel, but this is a Num |}];
  check (inputs ^ "let a = zscore(x, rolling)");
  [%expect {| t.hto:3:19: error: `rolling` is not a zscore mode: use `expanding` or `full_sample` |}];
  check (inputs ^ "let a = zscore(x, 30s)");
  [%expect {| t.hto:3:19: error: the second argument of `zscore` must be a zscore mode: `expanding` or `full_sample` |}];
  check (inputs ^ "let a = zscore(nope, wrong)");
  [%expect {| t.hto:3:16: error: unknown name `nope` |}]

let%expect_test "an unknown function is reported at its name" =
  check (inputs ^ "let a = mystery(x)");
  [%expect {|
    t.hto:3:9: error: unknown function `mystery`
      hint  : the functions are `shift`, `lead`, `rolling`, `paired`, `bar`, `asof`, `zscore`, `minmax`, `ewm`, `fill`, `across`, `present`, `top` and `ever`
    |}];
  check (inputs ^ "let a = shift((mystery(x)), 1s)");
  [%expect {|
    t.hto:3:16: error: unknown function `mystery`
      hint  : the functions are `shift`, `lead`, `rolling`, `paired`, `bar`, `asof`, `zscore`, `minmax`, `ewm`, `fill`, `across`, `present`, `top` and `ever`
    |}]

let%expect_test "each kind of step that raises a lag is named as a cause" =
  check (inputs ^ "feature f = lead(x, 5s)");
  [%expect {|
    t.hto:3:13: error: feature reads the future
      feature `f` has lag +5s, and a feature needs a lag of zero or less
      cause : lead(..., 5s) at 3:13 adds +5s
      hint  : shift the result back by 5s, or make this a `label`
    |}];
  check (inputs ^ "feature f = rolling(x, 10s, centred, mean)");
  [%expect {|
    t.hto:3:13: error: feature reads the future
      feature `f` has lag +5s, and a feature needs a lag of zero or less
      cause : rolling(..., 10s, centred, ...) at 3:13 adds +5s
      hint  : use `trailing`, or shift the input back by 5s
    |}];
  check (inputs ^ "feature f = bar(x, 1s, last, at_start)");
  [%expect {|
    t.hto:3:13: error: feature reads the future
      feature `f` has lag +1s, and a feature needs a lag of zero or less
      cause : bar(..., 1s, ..., at_start) at 3:13 adds +1s
      hint  : stamp bars at their end time, which is the default here
    |}];
  check (inputs ^ "feature f = asof(x, x, forward)");
  [%expect {|
    t.hto:3:13: error: feature reads the future
      feature `f` has lag `future`, and a feature needs a lag of zero or less
      cause : asof(..., forward) at 3:13 reads the next row, however far ahead
      hint  : use `backward`, which is the default here
    |}];
  check (inputs ^ "feature f = zscore(x, full_sample)");
  [%expect {|
    t.hto:3:13: error: feature reads the future
      feature `f` has lag `future`, and a feature needs a lag of zero or less
      cause : zscore(..., full_sample) at 3:13 uses the whole sample
      hint  : use `expanding`
    |}];
  check (inputs ^ "feature f = late");
  [%expect {|
    t.hto:3:13: error: feature reads the future
      feature `f` has lag +5ms, and a feature needs a lag of zero or less
      cause : input `late` at 2:7 is declared with lag +5ms
      hint  : shift `late` back by 5ms or more, in whole bars of 1s
    |}];
  check (inputs ^ "let a : Stream[event, lag 2s] = x\nfeature f = a");
  [%expect {|
    t.hto:4:13: error: feature reads the future
      feature `f` has lag +2s, and a feature needs a lag of zero or less
      cause : `a` at 3:5 is declared with lag +2s
      hint  : the value has lag 0s, so declare that or leave the annotation off
    |}]

let%expect_test "a cause points at the function's name, even inside brackets" =
  check (inputs ^ "feature f = (lead(x, 5s)) * 2");
  [%expect {|
    t.hto:3:13: error: feature reads the future
      feature `f` has lag +5s, and a feature needs a lag of zero or less
      cause : lead(..., 5s) at 3:14 adds +5s
      hint  : shift the result back by 5s, or make this a `label`
    |}];
  check (inputs ^ "feature f = (rolling(x, 10s, centred, mean))");
  [%expect {|
    t.hto:3:13: error: feature reads the future
      feature `f` has lag +5s, and a feature needs a lag of zero or less
      cause : rolling(..., 10s, centred, ...) at 3:14 adds +5s
      hint  : use `trailing`, or shift the input back by 5s
    |}];
  check (inputs ^ "feature f = ((bar(x, 1s, last, at_start)))");
  [%expect {|
    t.hto:3:13: error: feature reads the future
      feature `f` has lag +1s, and a feature needs a lag of zero or less
      cause : bar(..., 1s, ..., at_start) at 3:15 adds +1s
      hint  : stamp bars at their end time, which is the default here
    |}];
  check (inputs ^ "feature f = (asof(x, x, forward))");
  [%expect {|
    t.hto:3:13: error: feature reads the future
      feature `f` has lag `future`, and a feature needs a lag of zero or less
      cause : asof(..., forward) at 3:14 reads the next row, however far ahead
      hint  : use `backward`, which is the default here
    |}];
  check (inputs ^ "feature f = (zscore(x, full_sample))");
  [%expect {|
    t.hto:3:13: error: feature reads the future
      feature `f` has lag `future`, and a feature needs a lag of zero or less
      cause : zscore(..., full_sample) at 3:14 uses the whole sample
      hint  : use `expanding`
    |}]

let%expect_test "causes are listed earliest first, through lets and names" =
  check
    (inputs
   ^ "let a = lead(x, 5s)\nlet b = rolling(a, 10s, centred, mean)\nlet c = bar(b, 1s, last, at_start)\n\
      label y = c\nfeature f = y * 2");
  [%expect {|
    t.hto:7:13: error: feature reads the future
      feature `f` has lag +11s, and a feature needs a lag of zero or less
      cause : lead(..., 5s) at 3:9 adds +5s
      hint  : shift the result back by 5s, or make this a `label`
      cause : rolling(..., 10s, centred, ...) at 4:9 adds +5s
      hint  : use `trailing`, or shift the input back by 5s
      cause : bar(..., 1s, ..., at_start) at 5:9 adds +1s
      hint  : stamp bars at their end time, which is the default here
    |}]

let%expect_test "a shift lowers the lag and leaves the causes in place" =
  check (inputs ^ "feature f = shift(lead(x, 5s), 4s)");
  [%expect {|
    t.hto:3:13: error: feature reads the future
      feature `f` has lag +1s, and a feature needs a lag of zero or less
      cause : lead(..., 5s) at 3:19 adds +5s
      hint  : shift the result back by 5s, or make this a `label`
    |}];
  check (inputs ^ "feature f = lead(shift(lead(x, 5s), 5s), 1s)");
  [%expect {|
    t.hto:3:13: error: feature reads the future
      feature `f` has lag +1s, and a feature needs a lag of zero or less
      cause : lead(..., 5s) at 3:24 adds +5s
      hint  : shift the result back by 5s, or make this a `label`
      cause : lead(..., 1s) at 3:13 adds +1s
      hint  : shift the result back by 1s, or make this a `label`
    |}]

let%expect_test "a step that adds nothing is not a cause" =
  check (inputs ^ "feature f = lead(late, 0s)");
  [%expect {|
    t.hto:3:13: error: feature reads the future
      feature `f` has lag +5ms, and a feature needs a lag of zero or less
      cause : input `late` at 2:7 is declared with lag +5ms
      hint  : shift `late` back by 5ms or more, in whole bars of 1s
    |}];
  check (inputs ^ "feature f = rolling(late, 1s, centred, mean)");
  [%expect {|
    t.hto:3:13: error: feature reads the future
      feature `f` has lag +5ms, and a feature needs a lag of zero or less
      cause : input `late` at 2:7 is declared with lag +5ms
      hint  : shift `late` back by 5ms or more, in whole bars of 1s
    |}]

let%expect_test "a number or a minus sign changes neither the lag nor the causes" =
  check (inputs ^ "feature f = 2 * lead(x, 5s)");
  [%expect {|
    t.hto:3:13: error: feature reads the future
      feature `f` has lag +5s, and a feature needs a lag of zero or less
      cause : lead(..., 5s) at 3:17 adds +5s
      hint  : shift the result back by 5s, or make this a `label`
    |}];
  check (inputs ^ "feature f = -late * 2");
  [%expect {|
    t.hto:3:13: error: feature reads the future
      feature `f` has lag +5ms, and a feature needs a lag of zero or less
      cause : input `late` at 2:7 is declared with lag +5ms
      hint  : shift `late` back by 5ms or more, in whole bars of 1s
    |}]

let%expect_test "combining keeps the causes of the later side" =
  check (inputs ^ "let a = lead(x, 5s)\nlet b = lead(x, 1s)\nfeature f = a + b");
  [%expect {|
    t.hto:5:13: error: feature reads the future
      feature `f` has lag +5s, and a feature needs a lag of zero or less
      cause : lead(..., 5s) at 3:9 adds +5s
      hint  : shift the result back by 5s, or make this a `label`
    |}];
  check (inputs ^ "let a = lead(x, 5s)\nlet b = lead(x, 1s)\nfeature f = b / a");
  [%expect {|
    t.hto:5:13: error: feature reads the future
      feature `f` has lag +5s, and a feature needs a lag of zero or less
      cause : lead(..., 5s) at 3:9 adds +5s
      hint  : shift the result back by 5s, or make this a `label`
    |}];
  check (inputs ^ "let a = bar(x, 1s, last, at_start)\nfeature f = a / shift(a, 1s) - 1");
  [%expect {|
    t.hto:4:13: error: feature reads the future
      feature `f` has lag +1s, and a feature needs a lag of zero or less
      cause : bar(..., 1s, ..., at_start) at 3:9 adds +1s
      hint  : stamp bars at their end time, which is the default here
    |}];
  check (inputs ^ "input slow : Stream[event, lag 5ms]\nfeature f = asof(x, late) + slow");
  [%expect {|
    t.hto:4:13: error: feature reads the future
      feature `f` has lag +5ms, and a feature needs a lag of zero or less
      cause : input `late` at 2:7 is declared with lag +5ms
      hint  : shift `late` back by 5ms or more, in whole bars of 1s
      cause : input `slow` at 3:7 is declared with lag +5ms
      hint  : shift `slow` back by 5ms or more
    |}]

let%expect_test "when both sides are equally late, both are named, once each" =
  check (inputs ^ "let a = lead(x, 5s)\nlet b = rolling(x, 10s, centred, sum)\nfeature f = a + b");
  [%expect {|
    t.hto:5:13: error: feature reads the future
      feature `f` has lag +5s, and a feature needs a lag of zero or less
      cause : lead(..., 5s) at 3:9 adds +5s
      hint  : shift the result back by 5s, or make this a `label`
      cause : rolling(..., 10s, centred, ...) at 4:9 adds +5s
      hint  : use `trailing`, or shift the input back by 5s
    |}];
  check (inputs ^ "let a = lead(x, 5s)\nfeature f = a * a + a");
  [%expect {|
    t.hto:4:13: error: feature reads the future
      feature `f` has lag +5s, and a feature needs a lag of zero or less
      cause : lead(..., 5s) at 3:9 adds +5s
      hint  : shift the result back by 5s, or make this a `label`
    |}]

let%expect_test "once a lag is future, later finite steps are not listed" =
  check (inputs ^ "feature f = lead(zscore(x, full_sample), 5s)");
  [%expect {|
    t.hto:3:13: error: feature reads the future
      feature `f` has lag `future`, and a feature needs a lag of zero or less
      cause : zscore(..., full_sample) at 3:18 uses the whole sample
      hint  : use `expanding`
    |}];
  check (inputs ^ "feature f = zscore(lead(x, 5s), full_sample)");
  [%expect {|
    t.hto:3:13: error: feature reads the future
      feature `f` has lag `future`, and a feature needs a lag of zero or less
      cause : lead(..., 5s) at 3:20 adds +5s
      hint  : shift the result back by 5s, or make this a `label`
      cause : zscore(..., full_sample) at 3:13 uses the whole sample
      hint  : use `expanding`
    |}];
  check (inputs ^ "feature f = zscore(x, full_sample) + lead(x, 5s)");
  [%expect {|
    t.hto:3:13: error: feature reads the future
      feature `f` has lag `future`, and a feature needs a lag of zero or less
      cause : zscore(..., full_sample) at 3:13 uses the whole sample
      hint  : use `expanding`
    |}]

let%expect_test "an annotation that tries to lower a lag is told the causes" =
  check (inputs ^ "let a : Stream[event, lag 0ms] = lead(x, 5s)");
  [%expect {|
    t.hto:3:9: error: an annotation cannot lower a lag
      `a` is declared with lag 0s, but its value has lag +5s
      cause : lead(..., 5s) at 3:34 adds +5s
      hint  : declare `a` with lag 5s or later, or leave the annotation off
    |}];
  check (inputs ^ "let a : Stream[bar 1s, lag 0ms] = late");
  [%expect {|
    t.hto:3:9: error: an annotation cannot lower a lag
      `a` is declared with lag 0s, but its value has lag +5ms
      cause : input `late` at 2:7 is declared with lag +5ms
      hint  : declare `a` with lag 5ms or later, or leave the annotation off
    |}]

let%expect_test "the target program checks from end to end" =
  check (read_file "../examples/pipeline.hto");
  [%expect {|
    input mid : Stream[event, lag 0s]
    input flow : Stream[event, lag 0s]
    let mid_1s : Stream[bar 1s, lag 0s]
    let ret_1s : Stream[bar 1s, lag 0s]
    let vol_60 : Stream[bar 1s, lag 0s]
    let flow_1s : Stream[bar 1s, lag 0s]
    feature momentum : Stream[bar 1s, lag 0s]
    feature imbalance : Stream[bar 1s, lag 0s]
    label fwd_ret : Stream[bar 1s, lag 5s]
    |}]

let%expect_test "the centred-window leak is rejected" =
  check (read_file "../examples/leak_window.hto");
  [%expect {|
    t.hto:11:18: error: feature reads the future
      feature `smooth` has lag +5s, and a feature needs a lag of zero or less
      cause : rolling(..., 10s, centred, ...) at 11:18 adds +5s
      hint  : use `trailing`, or shift the input back by 5s
    |}]

let%expect_test "the start-stamped bar leak is rejected" =
  check (read_file "../examples/leak_bar.hto");
  [%expect {|
    t.hto:12:16: error: feature reads the future
      feature `jump` has lag +1s, and a feature needs a lag of zero or less
      cause : bar(..., 1s, ..., at_start) at 11:15 adds +1s
      hint  : stamp bars at their end time, which is the default here
    |}]

let%expect_test "the full-sample leak is rejected" =
  check (read_file "../examples/leak_zscore.hto");
  [%expect {|
    t.hto:11:13: error: feature reads the future
      feature `z` has lag `future`, and a feature needs a lag of zero or less
      cause : zscore(..., full_sample) at 11:13 uses the whole sample
      hint  : use `expanding`
    |}]

let%expect_test "the leak programs are rejected with exactly the text in their .expected files" =
  against_expected "leak_window";
  against_expected "leak_bar";
  against_expected "leak_zscore";
  [%expect {|
    leak_window.hto is rejected exactly as leak_window.expected says
    leak_bar.hto is rejected exactly as leak_bar.expected says
    leak_zscore.hto is rejected exactly as leak_zscore.expected says
    |}]

let%expect_test "an input declared late is told how far to shift, in bars on a bar grid" =
  check "input slow : Stream[event, lag 5ms]\nfeature f = slow";
  [%expect {|
    t.hto:2:13: error: feature reads the future
      feature `f` has lag +5ms, and a feature needs a lag of zero or less
      cause : input `slow` at 1:7 is declared with lag +5ms
      hint  : shift `slow` back by 5ms or more
    |}];
  check "input late : Stream[bar 1s, lag 5ms]\nfeature f = late";
  [%expect {|
    t.hto:2:13: error: feature reads the future
      feature `f` has lag +5ms, and a feature needs a lag of zero or less
      cause : input `late` at 1:7 is declared with lag +5ms
      hint  : shift `late` back by 5ms or more, in whole bars of 1s
    |}];
  check "input late : Stream[bar 1min, lag 90s]\nfeature f = late";
  [%expect {|
    t.hto:2:13: error: feature reads the future
      feature `f` has lag +90s, and a feature needs a lag of zero or less
      cause : input `late` at 1:7 is declared with lag +90s
      hint  : shift `late` back by 90s or more, in whole bars of 1min
    |}]

let%expect_test "a rejected annotation is told the lag it could declare" =
  check (inputs ^ "let a : Stream[event, lag 1s] = lead(x, 5s)");
  [%expect {|
    t.hto:3:9: error: an annotation cannot lower a lag
      `a` is declared with lag +1s, but its value has lag +5s
      cause : lead(..., 5s) at 3:33 adds +5s
      hint  : declare `a` with lag 5s or later, or leave the annotation off
    |}];
  check (inputs ^ "let a : Stream[event, lag -1s] = x");
  [%expect {|
    t.hto:3:9: error: an annotation cannot lower a lag
      `a` is declared with lag -1s, but its value has lag 0s
      hint  : declare `a` with lag 0s or later, or leave the annotation off
    |}];
  check (inputs ^ "let a : Stream[event, lag 9223372036s] = zscore(x, full_sample)");
  [%expect {|
    t.hto:3:9: error: an annotation cannot lower a lag
      `a` is declared with lag +9223372036s, but its value has lag `future`
      cause : zscore(..., full_sample) at 3:42 uses the whole sample
      hint  : leave the annotation off: a declared lag cannot be `future`
    |}]

let%expect_test "following a hint makes the program pass" =
  (* Each line is a rejected feature from the tests above, rewritten the
     way its hint says. Every one of them must now be accepted. *)
  check
    (inputs
   ^ "input slow : Stream[event, lag 5ms]\n\
      feature window_a = rolling(x, 10s, trailing, mean)\n\
      feature window_b = rolling(shift(x, 5s), 10s, centred, mean)\n\
      feature bar_a = bar(x, 1s, last)\n\
      feature z_a = zscore(x, expanding)\n\
      feature lead_a = shift(lead(x, 5s), 5s)\n\
      label lead_b = lead(x, 5s)\n\
      feature asof_a = asof(x, x, backward)\n\
      feature asof_b = asof(x, x)\n\
      feature slow_a = shift(slow, 5ms)\n\
      feature late_a = shift(late, 1s)\n\
      let ann_a : Stream[event, lag 5s] = lead(x, 5s)\n\
      let ann_b = lead(x, 5s)");
  [%expect {|
    input x : Stream[event, lag 0s]
    input late : Stream[bar 1s, lag 5ms]
    input slow : Stream[event, lag 5ms]
    feature window_a : Stream[event, lag 0s]
    feature window_b : Stream[event, lag 0s]
    feature bar_a : Stream[bar 1s, lag 0s]
    feature z_a : Stream[event, lag 0s]
    feature lead_a : Stream[event, lag 0s]
    label lead_b : Stream[event, lag 5s]
    feature asof_a : Stream[event, lag 0s]
    feature asof_b : Stream[event, lag 0s]
    feature slow_a : Stream[event, lag 0s]
    feature late_a : Stream[bar 1s, lag -995ms]
    let ann_a : Stream[event, lag 5s]
    let ann_b : Stream[event, lag 5s]
    |}]

let%expect_test "lexer and syntax errors come through unchanged" =
  check "input x : Stream[event, lag 1.5s]";
  [%expect {| t.hto:1:29: error: a duration must be a whole number of its unit; write 1500ms, not 1.5s |}];
  check "let = 1";
  [%expect {| t.hto:1:5: error: syntax error: unexpected `=` |}]

let%expect_test "the target program with the mid-price carried forward checks" =
  check (read_file "../examples/pipeline_carry.hto");
  [%expect {|
    input mid : Stream[event, lag 0s]
    input flow : Stream[event, lag 0s]
    let clock : Stream[bar 1s, lag 0s]
    let mid_1s : Stream[bar 1s, lag 0s]
    let ret_1s : Stream[bar 1s, lag 0s]
    let vol_60 : Stream[bar 1s, lag 0s]
    let flow_1s : Stream[bar 1s, lag 0s]
    feature momentum : Stream[bar 1s, lag 0s]
    feature imbalance : Stream[bar 1s, lag 0s]
    label fwd_ret : Stream[bar 1s, lag 5s]
    |}]

let%expect_test "fill keeps the grid and the lag of its stream" =
  check
    (inputs
   ^ "let a = fill(x, 0)\nlet b = fill(late, -1)\nlet c = fill(lead(x, 2s), 1 / 2)\n\
      let d = shift(fill(late, 0), 1s)\nlet e = fill(zscore(x, full_sample), 0)\n\
      feature f = fill(rolling(bar(x, 1s, sum), 10s, trailing, sum), 0)\nlabel g = fill(late, 3)");
  [%expect {|
    input x : Stream[event, lag 0s]
    input late : Stream[bar 1s, lag 5ms]
    let a : Stream[event, lag 0s]
    let b : Stream[bar 1s, lag 5ms]
    let c : Stream[event, lag 2s]
    let d : Stream[bar 1s, lag -995ms]
    let e : Stream[event, lag future]
    feature f : Stream[bar 1s, lag 0s]
    label g : Stream[bar 1s, lag 5ms]
    |}]

let%expect_test "a late stream is still late after fill, and its causes come through" =
  check (inputs ^ "feature f = fill(late, 0)");
  [%expect {|
    t.hto:3:13: error: feature reads the future
      feature `f` has lag +5ms, and a feature needs a lag of zero or less
      cause : input `late` at 2:7 is declared with lag +5ms
      hint  : shift `late` back by 5ms or more, in whole bars of 1s
    |}];
  check (inputs ^ "feature f = fill(lead(x, 5s), 0)");
  [%expect {|
    t.hto:3:13: error: feature reads the future
      feature `f` has lag +5s, and a feature needs a lag of zero or less
      cause : lead(..., 5s) at 3:18 adds +5s
      hint  : shift the result back by 5s, or make this a `label`
    |}];
  check (inputs ^ "let a : Stream[event, lag 0ms] = fill(lead(x, 5s), 0)");
  [%expect {|
    t.hto:3:9: error: an annotation cannot lower a lag
      `a` is declared with lag 0s, but its value has lag +5s
      cause : lead(..., 5s) at 3:39 adds +5s
      hint  : declare `a` with lag 5s or later, or leave the annotation off
    |}]

let%expect_test "fill checks its arguments, the stream first" =
  check (inputs ^ "let a = fill(x)");
  [%expect {| t.hto:3:9: error: `fill` takes 2 arguments (a stream, and a number or a stream), but got 1 |}];
  check (inputs ^ "let a = fill(x, 0, 0)");
  [%expect {| t.hto:3:9: error: `fill` takes 2 arguments (a stream, and a number or a stream), but got 3 |}];
  check (inputs ^ "let a = fill(x, late)");
  [%expect {| t.hto:3:9: error: the two arguments of `fill` are on different grids, `event` and `bar 1s`: bring them to one grid with `bar` or `asof` first |}];
  check (inputs ^ "let a = fill(x, 5s)");
  [%expect {| t.hto:3:17: error: the second argument of `fill` must be a number, a stream or a panel, but this is a Duration |}];
  check (inputs ^ "let a = fill(1, 0)");
  [%expect {| t.hto:3:14: error: the first argument of `fill` must be a stream or a panel, but this is a Num |}];
  check (inputs ^ "let a = fill(1, 5s)");
  [%expect {| t.hto:3:14: error: the first argument of `fill` must be a stream or a panel, but this is a Num |}];
  check (inputs ^ "let a = fill(nope, 5s)");
  [%expect {| t.hto:3:14: error: unknown name `nope` |}];
  check (inputs ^ "let a = fill(x, expanding)");
  [%expect {| t.hto:3:17: error: unknown name `expanding` |}]

let%expect_test "the filled program checks" =
  check (read_file "../examples/pipeline_fill.hto");
  [%expect {|
    input mid : Stream[event, lag 0s]
    input flow : Stream[event, lag 0s]
    let clock : Stream[bar 1s, lag 0s]
    let mid_1s : Stream[bar 1s, lag 0s]
    let ret_1s : Stream[bar 1s, lag 0s]
    let vol_60 : Stream[bar 1s, lag 0s]
    let flow_1s : Stream[bar 1s, lag 0s]
    feature momentum : Stream[bar 1s, lag 0s]
    feature imbalance : Stream[bar 1s, lag 0s]
    label fwd_ret : Stream[bar 1s, lag 5s]
    |}]

let%expect_test "a minimum count changes neither the grid nor the lag of a window" =
  check
    (inputs
   ^ "let a = rolling(x, 10s, trailing, mean, 5)\nlet b = rolling(x, 10s, centred, std, 2)\n\
      let c = rolling(late, 3s, centred, sum, 1)\nlet d = rolling(x, 10s, trailing, count, 010)\n\
      let e = rolling(x, 1s, trailing, max, 999999999)\n\
      feature f = rolling(bar(x, 1s, sum), 60s, trailing, std, 30)\n\
      label g = rolling(lead(x, 2s), 4s, trailing, first, 2)");
  [%expect {|
    input x : Stream[event, lag 0s]
    input late : Stream[bar 1s, lag 5ms]
    let a : Stream[event, lag 0s]
    let b : Stream[event, lag 5s]
    let c : Stream[bar 1s, lag 1005ms]
    let d : Stream[event, lag 0s]
    let e : Stream[event, lag 0s]
    feature f : Stream[bar 1s, lag 0s]
    label g : Stream[event, lag 2s]
    |}]

let%expect_test "a centred window with a minimum count is late for the same reason as without" =
  check (inputs ^ "feature f = rolling(x, 10s, centred, mean, 3)");
  [%expect {|
    t.hto:3:13: error: feature reads the future
      feature `f` has lag +5s, and a feature needs a lag of zero or less
      cause : rolling(..., 10s, centred, ...) at 3:13 adds +5s
      hint  : use `trailing`, or shift the input back by 5s
    |}];
  check (inputs ^ "feature f = rolling(x, 10s, centred, mean)");
  [%expect {|
    t.hto:3:13: error: feature reads the future
      feature `f` has lag +5s, and a feature needs a lag of zero or less
      cause : rolling(..., 10s, centred, ...) at 3:13 adds +5s
      hint  : use `trailing`, or shift the input back by 5s
    |}]

let%expect_test "a minimum count is a whole number from 1 up, written in the program" =
  check (inputs ^ "let a = rolling(x, 10s, trailing, mean, 0)");
  [%expect {| t.hto:3:41: error: the fifth argument of `rolling` must be a minimum count: a whole number from 1 to 999999999, such as `10` |}];
  check (inputs ^ "let a = rolling(x, 10s, trailing, mean, 000)");
  [%expect {| t.hto:3:41: error: the fifth argument of `rolling` must be a minimum count: a whole number from 1 to 999999999, such as `10` |}];
  check (inputs ^ "let a = rolling(x, 10s, trailing, mean, 1.5)");
  [%expect {| t.hto:3:41: error: the fifth argument of `rolling` must be a minimum count: a whole number from 1 to 999999999, such as `10` |}];
  check (inputs ^ "let a = rolling(x, 10s, trailing, mean, 10.0)");
  [%expect {| t.hto:3:41: error: the fifth argument of `rolling` must be a minimum count: a whole number from 1 to 999999999, such as `10` |}];
  check (inputs ^ "let a = rolling(x, 10s, trailing, mean, -1)");
  [%expect {| t.hto:3:41: error: the fifth argument of `rolling` must be a minimum count: a whole number from 1 to 999999999, such as `10` |}];
  check (inputs ^ "let a = rolling(x, 10s, trailing, mean, 1 + 1)");
  [%expect {| t.hto:3:41: error: the fifth argument of `rolling` must be a minimum count: a whole number from 1 to 999999999, such as `10` |}];
  check (inputs ^ "let k = 3\nlet a = rolling(x, 10s, trailing, mean, k)");
  [%expect {| t.hto:4:41: error: the fifth argument of `rolling` must be a minimum count: a whole number from 1 to 999999999, such as `10` |}];
  check (inputs ^ "let a = rolling(x, 10s, trailing, mean, nope)");
  [%expect {| t.hto:3:41: error: the fifth argument of `rolling` must be a minimum count: a whole number from 1 to 999999999, such as `10` |}];
  check (inputs ^ "let a = rolling(x, 10s, trailing, mean, 5s)");
  [%expect {| t.hto:3:41: error: the fifth argument of `rolling` must be a minimum count: a whole number from 1 to 999999999, such as `10` |}];
  check (inputs ^ "let a = rolling(x, 10s, trailing, mean, x)");
  [%expect {| t.hto:3:41: error: the fifth argument of `rolling` must be a minimum count: a whole number from 1 to 999999999, such as `10` |}];
  check (inputs ^ "let a = rolling(x, 10s, trailing, mean, 1000000000)");
  [%expect {| t.hto:3:41: error: the fifth argument of `rolling` must be a minimum count: a whole number from 1 to 999999999, such as `10` |}];
  check (inputs ^ "let a = rolling(x, 10s, trailing, mean, 5, 5)");
  [%expect {| t.hto:3:9: error: `rolling` takes 4 or 5 arguments (a stream, a window, a window mode, an aggregation and an optional minimum count), but got 6 |}]

let%expect_test "the earlier arguments of rolling are judged before the minimum count" =
  check (inputs ^ "let a = rolling(x, 10s, trailing, median, 0)");
  [%expect {| t.hto:3:35: error: `median` is not an aggregation: use `sum`, `mean`, `std`, `min`, `max`, `first`, `last` or `count` |}];
  check (inputs ^ "let a = rolling(x, 0s, trailing, mean, 0)");
  [%expect {| t.hto:3:20: error: the window in `rolling` must be longer than zero |}];
  check (inputs ^ "let a = rolling(late, 1500ms, trailing, mean, 0)");
  [%expect {| t.hto:3:23: error: on grid `bar 1s`, the window in `rolling` must be a whole number of bars, but 1500ms is not |}]

let%expect_test "fill from a second stream keeps the grid and takes the later lag" =
  check
    (inputs
   ^ "let a = fill(x, shift(x, 1s))\nlet b = fill(late, shift(late, 1s))\n\
      let c = fill(x, lead(x, 2s))\nlet d = fill(lead(x, 2s), x)\n\
      let e = fill(x, zscore(x, full_sample))\nlet g = fill(bar(x, 1s, mean), late)\n\
      let h = fill(shift(x, 5s), shift(x, 2s))\n\
      feature f = fill(rolling(bar(x, 1s, sum), 10s, trailing, mean, 5), rolling(bar(x, 1s, \
      sum), 60s, trailing, mean))");
  [%expect {|
    input x : Stream[event, lag 0s]
    input late : Stream[bar 1s, lag 5ms]
    let a : Stream[event, lag 0s]
    let b : Stream[bar 1s, lag 5ms]
    let c : Stream[event, lag 2s]
    let d : Stream[event, lag 2s]
    let e : Stream[event, lag future]
    let g : Stream[bar 1s, lag 5ms]
    let h : Stream[event, lag -2s]
    feature f : Stream[bar 1s, lag 0s]
    |}]

let%expect_test "a fill from a late stream is late, and the later side is the cause" =
  check (inputs ^ "feature f = fill(x, lead(x, 5s))");
  [%expect {|
    t.hto:3:13: error: feature reads the future
      feature `f` has lag +5s, and a feature needs a lag of zero or less
      cause : lead(..., 5s) at 3:21 adds +5s
      hint  : shift the result back by 5s, or make this a `label`
    |}];
  check (inputs ^ "feature f = fill(lead(x, 5s), x)");
  [%expect {|
    t.hto:3:13: error: feature reads the future
      feature `f` has lag +5s, and a feature needs a lag of zero or less
      cause : lead(..., 5s) at 3:18 adds +5s
      hint  : shift the result back by 5s, or make this a `label`
    |}];
  check (inputs ^ "feature f = fill(lead(x, 5s), rolling(x, 10s, centred, mean))");
  [%expect {|
    t.hto:3:13: error: feature reads the future
      feature `f` has lag +5s, and a feature needs a lag of zero or less
      cause : lead(..., 5s) at 3:18 adds +5s
      hint  : shift the result back by 5s, or make this a `label`
      cause : rolling(..., 10s, centred, ...) at 3:31 adds +5s
      hint  : use `trailing`, or shift the input back by 5s
    |}];
  check (inputs ^ "feature f = fill(lead(x, 2s), rolling(x, 10s, centred, mean))");
  [%expect {|
    t.hto:3:13: error: feature reads the future
      feature `f` has lag +5s, and a feature needs a lag of zero or less
      cause : rolling(..., 10s, centred, ...) at 3:31 adds +5s
      hint  : use `trailing`, or shift the input back by 5s
    |}];
  check (inputs ^ "feature f = fill(bar(x, 1s, sum), late)");
  [%expect {|
    t.hto:3:13: error: feature reads the future
      feature `f` has lag +5ms, and a feature needs a lag of zero or less
      cause : input `late` at 2:7 is declared with lag +5ms
      hint  : shift `late` back by 5ms or more, in whole bars of 1s
    |}];
  check (inputs ^ "feature f = fill(x, asof(x, x, forward))");
  [%expect {|
    t.hto:3:13: error: feature reads the future
      feature `f` has lag `future`, and a feature needs a lag of zero or less
      cause : asof(..., forward) at 3:21 reads the next row, however far ahead
      hint  : use `backward`, which is the default here
    |}]

let%expect_test "the two streams of a fill must be on one grid" =
  check (inputs ^ "let a = fill(late, x)");
  [%expect {| t.hto:3:9: error: the two arguments of `fill` are on different grids, `bar 1s` and `event`: bring them to one grid with `bar` or `asof` first |}];
  check (inputs ^ "let a = fill(bar(x, 1s, sum), bar(x, 2s, sum))");
  [%expect {| t.hto:3:9: error: the two arguments of `fill` are on different grids, `bar 1s` and `bar 2s`: bring them to one grid with `bar` or `asof` first |}];
  check (inputs ^ "let a = fill(late, nope)");
  [%expect {| t.hto:3:20: error: unknown name `nope` |}];
  check (inputs ^ "let a = fill(1, late)");
  [%expect {| t.hto:3:14: error: the first argument of `fill` must be a stream or a panel, but this is a Num |}]

let%expect_test "the program that waits for enough data checks" =
  check (read_file "../examples/pipeline_enough.hto");
  [%expect {|
    input mid : Stream[event, lag 0s]
    input flow : Stream[event, lag 0s]
    let mid_1s : Stream[bar 1s, lag 0s]
    let ret_1s : Stream[bar 1s, lag 0s]
    let vol_fast : Stream[bar 1s, lag 0s]
    let vol_slow : Stream[bar 1s, lag 0s]
    let vol : Stream[bar 1s, lag 0s]
    let flow_1s : Stream[bar 1s, lag 0s]
    feature momentum : Stream[bar 1s, lag 0s]
    feature imbalance : Stream[bar 1s, lag 0s]
    label fwd_ret : Stream[bar 1s, lag 5s]
    |}]

(* --- panels and universes --- *)

let many =
  "input p : Panel[event, lag 0ms]\ninput q : Panel[bar 1s, lag 5ms]\n\
   input x : Stream[event, lag 0ms]\ninput late : Stream[bar 1s, lag 5ms]\n\
   input u : Universe[bar 1s, lag 0ms]\n"

let%expect_test "panel and universe types are declared and printed" =
  check (many ^ "input early : Panel[event, lag -2ms]\ninput slow : Universe[bar 1min, lag 30s]");
  [%expect {|
    input p : Panel[event, lag 0s]
    input q : Panel[bar 1s, lag 5ms]
    input x : Stream[event, lag 0s]
    input late : Stream[bar 1s, lag 5ms]
    input u : Universe[bar 1s, lag 0s]
    input early : Panel[event, lag -2ms]
    input slow : Universe[bar 1min, lag 30s]
    |}]

let%expect_test "every function gives a panel the type it gives a stream" =
  check
    (many
   ^ "let a = shift(p, 1s)\nlet b = lead(p, 2s)\nlet c = rolling(p, 10s, trailing, mean, 3)\n\
      let d = rolling(p, 10s, centred, std)\nlet e = bar(p, 1s, last)\n\
      let f = bar(p, 1s, sum, at_start)\nlet g = zscore(p, expanding)\n\
      let h = zscore(p, full_sample)\nlet i = fill(p, 0)\nlet j = rolling(q, 3s, centred, sum)\n\
      let k = -p\nlet l = bar(q, 1min, mean)\n\
      feature m = rolling(bar(p, 1s, last), 60s, trailing, std, 30)\n\
      label n = lead(bar(p, 1s, last), 5s) / bar(p, 1s, last) - 1");
  [%expect {|
    input p : Panel[event, lag 0s]
    input q : Panel[bar 1s, lag 5ms]
    input x : Stream[event, lag 0s]
    input late : Stream[bar 1s, lag 5ms]
    input u : Universe[bar 1s, lag 0s]
    let a : Panel[event, lag -1s]
    let b : Panel[event, lag 2s]
    let c : Panel[event, lag 0s]
    let d : Panel[event, lag 5s]
    let e : Panel[bar 1s, lag 0s]
    let f : Panel[bar 1s, lag 1s]
    let g : Panel[event, lag 0s]
    let h : Panel[event, lag future]
    let i : Panel[event, lag 0s]
    let j : Panel[bar 1s, lag 1005ms]
    let k : Panel[event, lag 0s]
    let l : Panel[bar 1min, lag 5ms]
    feature m : Panel[bar 1s, lag 0s]
    label n : Panel[bar 1s, lag 5s]
    |}];
  check
    ("input p : Stream[event, lag 0ms]\ninput q : Stream[bar 1s, lag 5ms]\n\
      let a = shift(p, 1s)\nlet b = lead(p, 2s)\nlet c = rolling(p, 10s, trailing, mean, 3)\n\
      let d = rolling(p, 10s, centred, std)\nlet e = bar(p, 1s, last)\n\
      let f = bar(p, 1s, sum, at_start)\nlet g = zscore(p, expanding)\n\
      let h = zscore(p, full_sample)\nlet i = fill(p, 0)\nlet j = rolling(q, 3s, centred, sum)\n\
      let k = -p\nlet l = bar(q, 1min, mean)\n\
      feature m = rolling(bar(p, 1s, last), 60s, trailing, std, 30)\n\
      label n = lead(bar(p, 1s, last), 5s) / bar(p, 1s, last) - 1");
  [%expect {|
    input p : Stream[event, lag 0s]
    input q : Stream[bar 1s, lag 5ms]
    let a : Stream[event, lag -1s]
    let b : Stream[event, lag 2s]
    let c : Stream[event, lag 0s]
    let d : Stream[event, lag 5s]
    let e : Stream[bar 1s, lag 0s]
    let f : Stream[bar 1s, lag 1s]
    let g : Stream[event, lag 0s]
    let h : Stream[event, lag future]
    let i : Stream[event, lag 0s]
    let j : Stream[bar 1s, lag 1005ms]
    let k : Stream[event, lag 0s]
    let l : Stream[bar 1min, lag 5ms]
    feature m : Stream[bar 1s, lag 0s]
    label n : Stream[bar 1s, lag 5s]
    |}]

let%expect_test "a stream beside a panel gives a panel, and two streams still give a stream" =
  check
    (many
   ^ "let a = p + x\nlet b = x - p\nlet c = p * p\nlet d = q / late\n\
      let e = late - shift(q, 1s)\nlet f = x + x\nlet g = 2 * p + 1\n\
      let h = asof(p, x)\nlet i = asof(x, p)\nlet j = asof(p, q)\nlet k = asof(x, late)\n\
      let l = fill(p, x)\nlet m = fill(x, p)\nlet n = fill(q, late)\nlet o = fill(late, late)\n\
      let r = asof(late, q)\nlet s = fill(q, shift(q, 1s))");
  [%expect {|
    input p : Panel[event, lag 0s]
    input q : Panel[bar 1s, lag 5ms]
    input x : Stream[event, lag 0s]
    input late : Stream[bar 1s, lag 5ms]
    input u : Universe[bar 1s, lag 0s]
    let a : Panel[event, lag 0s]
    let b : Panel[event, lag 0s]
    let c : Panel[event, lag 0s]
    let d : Panel[bar 1s, lag 5ms]
    let e : Panel[bar 1s, lag 5ms]
    let f : Stream[event, lag 0s]
    let g : Panel[event, lag 0s]
    let h : Panel[event, lag 0s]
    let i : Panel[event, lag 0s]
    let j : Panel[event, lag 5ms]
    let k : Stream[event, lag 5ms]
    let l : Panel[event, lag 0s]
    let m : Panel[event, lag 0s]
    let n : Panel[bar 1s, lag 5ms]
    let o : Stream[bar 1s, lag 5ms]
    let r : Panel[bar 1s, lag 5ms]
    let s : Panel[bar 1s, lag 5ms]
    |}]

let%expect_test "a panel that reads the future is refused, with the same causes as a stream" =
  check (many ^ "feature f = lead(p, 5s)");
  [%expect {|
    t.hto:6:13: error: feature reads the future
      feature `f` has lag +5s, and a feature needs a lag of zero or less
      cause : lead(..., 5s) at 6:13 adds +5s
      hint  : shift the result back by 5s, or make this a `label`
    |}];
  check (many ^ "feature f = p + lead(x, 2s)");
  [%expect {|
    t.hto:6:13: error: feature reads the future
      feature `f` has lag +2s, and a feature needs a lag of zero or less
      cause : lead(..., 2s) at 6:17 adds +2s
      hint  : shift the result back by 2s, or make this a `label`
    |}];
  check (many ^ "feature f = rolling(q, 3s, centred, mean)");
  [%expect {|
    t.hto:6:13: error: feature reads the future
      feature `f` has lag +1005ms, and a feature needs a lag of zero or less
      cause : input `q` at 2:7 is declared with lag +5ms
      hint  : shift `q` back by 5ms or more, in whole bars of 1s
      cause : rolling(..., 3s, centred, ...) at 6:13 adds +1s
      hint  : use `trailing`, or shift the input back by 1s
    |}];
  check (many ^ "feature f = fill(bar(p, 1s, last), q)");
  [%expect {|
    t.hto:6:13: error: feature reads the future
      feature `f` has lag +5ms, and a feature needs a lag of zero or less
      cause : input `q` at 2:7 is declared with lag +5ms
      hint  : shift `q` back by 5ms or more, in whole bars of 1s
    |}];
  check (many ^ "feature f = asof(p, x, forward)");
  [%expect {|
    t.hto:6:13: error: feature reads the future
      feature `f` has lag `future`, and a feature needs a lag of zero or less
      cause : asof(..., forward) at 6:13 reads the next row, however far ahead
      hint  : use `backward`, which is the default here
    |}];
  check (many ^ "label f = zscore(p, full_sample)\nfeature g = shift(f, 60min)");
  [%expect {|
    t.hto:7:13: error: feature reads the future
      feature `g` has lag `future`, and a feature needs a lag of zero or less
      cause : zscore(..., full_sample) at 6:11 uses the whole sample
      hint  : use `expanding`
    |}]

let%expect_test "panels and streams must be on one grid to be combined" =
  check (many ^ "let a = p + q");
  [%expect {| t.hto:6:9: error: the two sides of `+` are on different grids, `event` and `bar 1s`: bring them to one grid with `bar` or `asof` first |}];
  check (many ^ "let a = p - late");
  [%expect {| t.hto:6:9: error: the two sides of `-` are on different grids, `event` and `bar 1s`: bring them to one grid with `bar` or `asof` first |}];
  check (many ^ "let a = x * q");
  [%expect {| t.hto:6:9: error: the two sides of `*` are on different grids, `event` and `bar 1s`: bring them to one grid with `bar` or `asof` first |}];
  check (many ^ "let a = fill(p, q)");
  [%expect {| t.hto:6:9: error: the two arguments of `fill` are on different grids, `event` and `bar 1s`: bring them to one grid with `bar` or `asof` first |}];
  check (many ^ "let a = fill(late, p)");
  [%expect {| t.hto:6:9: error: the two arguments of `fill` are on different grids, `bar 1s` and `event`: bring them to one grid with `bar` or `asof` first |}];
  check (many ^ "let a = shift(q, 1500ms)");
  [%expect {| t.hto:6:18: error: on grid `bar 1s`, the amount in `shift` must be a whole number of bars, but 1500ms is not |}];
  check (many ^ "let a = bar(q, 1500ms, sum)");
  [%expect {| t.hto:6:16: error: rows on grid `bar 1s` cannot be grouped into bars of 1500ms: the new width must be a whole number of the old bars |}]

let%expect_test "a universe is declared, moved in time and annotated" =
  check
    (many
   ^ "let a = shift(u, 5s)\nlet b = lead(u, 1s)\nlet c : Universe[bar 1s, lag 2s] = u\n\
      let d = shift(lead(u, 3s), 3s)");
  [%expect {|
    input p : Panel[event, lag 0s]
    input q : Panel[bar 1s, lag 5ms]
    input x : Stream[event, lag 0s]
    input late : Stream[bar 1s, lag 5ms]
    input u : Universe[bar 1s, lag 0s]
    let a : Universe[bar 1s, lag -5s]
    let b : Universe[bar 1s, lag 1s]
    let c : Universe[bar 1s, lag 2s]
    let d : Universe[bar 1s, lag 0s]
    |}];
  check (many ^ "let a = shift(u, 1500ms)");
  [%expect {| t.hto:6:18: error: on grid `bar 1s`, the amount in `shift` must be a whole number of bars, but 1500ms is not |}];
  check (many ^ "let a : Universe[bar 1s, lag -1s] = u");
  [%expect {|
    t.hto:6:9: error: an annotation cannot lower a lag
      `a` is declared with lag -1s, but its value has lag 0s
      hint  : declare `a` with lag 0s or later, or leave the annotation off
    |}];
  check (many ^ "let a : Universe[bar 2s, lag 0ms] = u");
  [%expect {| t.hto:6:9: error: `a` is declared on grid `bar 2s`, but its value is on grid `bar 1s` |}]

let%expect_test "a universe is not a series" =
  check (many ^ "let a = u + 1");
  [%expect {| t.hto:6:9: error: a universe cannot be used in arithmetic |}];
  check (many ^ "let a = 1 + u");
  [%expect {| t.hto:6:13: error: a universe cannot be used in arithmetic |}];
  check (many ^ "let a = p * u");
  [%expect {| t.hto:6:13: error: a universe cannot be used in arithmetic |}];
  check (many ^ "let a = u + 5s");
  [%expect {| t.hto:6:13: error: a Duration cannot be used in arithmetic |}];
  check (many ^ "let a = -u");
  [%expect {| t.hto:6:10: error: a universe cannot be used in arithmetic |}];
  check (many ^ "let a = rolling(u, 5s, trailing, sum)");
  [%expect {| t.hto:6:17: error: the first argument of `rolling` must be a stream or a panel, but this is a universe |}];
  check (many ^ "let a = bar(u, 1min, count)");
  [%expect {| t.hto:6:13: error: the first argument of `bar` must be a stream or a panel, but this is a universe |}];
  check (many ^ "let a = asof(q, u)");
  [%expect {| t.hto:6:17: error: the second argument of `asof` must be a stream or a panel, but this is a universe |}];
  check (many ^ "let a = asof(u, q)");
  [%expect {| t.hto:6:14: error: the first argument of `asof` must be a stream or a panel, but this is a universe |}];
  check (many ^ "let a = zscore(u, expanding)");
  [%expect {| t.hto:6:16: error: the first argument of `zscore` must be a stream or a panel, but this is a universe |}];
  check (many ^ "let a = fill(u, 0)");
  [%expect {| t.hto:6:14: error: the first argument of `fill` must be a stream or a panel, but this is a universe |}];
  check (many ^ "let a = fill(q, u)");
  [%expect {| t.hto:6:17: error: the second argument of `fill` must be a number, a stream or a panel, but this is a universe |}];
  check (many ^ "let a = shift(p, u)");
  [%expect {| t.hto:6:18: error: the second argument of `shift` must be a duration, but this is a universe |}];
  check (many ^ "feature f = u");
  [%expect {| t.hto:6:13: error: a feature must be a stream or a panel, but this is a universe |}];
  check (many ^ "label f = lead(u, 1s)");
  [%expect {| t.hto:6:11: error: a label must be a stream or a panel, but this is a universe |}]

let%expect_test "a universe needs a bar grid, and every bar grid needs a width" =
  check "input v : Universe[event, lag 0ms]";
  [%expect {| t.hto:1:11: error: a universe needs a bar grid, such as `bar 1min` |}];
  check "input v : Universe[bar 0s, lag 0ms]";
  [%expect {| t.hto:1:11: error: a bar grid needs a width longer than zero |}];
  check "input v : Panel[bar 0s, lag 0ms]";
  [%expect {| t.hto:1:11: error: a bar grid needs a width longer than zero |}];
  check (many ^ "let v : Universe[event, lag 0ms] = u");
  [%expect {| t.hto:6:9: error: a universe needs a bar grid, such as `bar 1min` |}]

let%expect_test "an annotation must name the kind its value has" =
  check (many ^ "let a : Stream[event, lag 0ms] = p");
  [%expect {| t.hto:6:9: error: `a` is declared as a stream, but its value is a panel |}];
  check (many ^ "let a : Panel[event, lag 0ms] = x");
  [%expect {| t.hto:6:9: error: `a` is declared as a panel, but its value is a stream |}];
  check (many ^ "let a : Universe[bar 1s, lag 5ms] = q");
  [%expect {| t.hto:6:9: error: `a` is declared as a universe, but its value is a panel |}];
  check (many ^ "let a : Panel[bar 1s, lag 0ms] = u");
  [%expect {| t.hto:6:9: error: `a` is declared as a panel, but its value is a universe |}];
  check (many ^ "let a : Panel[bar 1s, lag 0ms] = p");
  [%expect {| t.hto:6:9: error: `a` is declared on grid `bar 1s`, but its value is on grid `event` |}];
  check (many ^ "let a : Panel[bar 1s, lag 0ms] = q");
  [%expect {|
    t.hto:6:9: error: an annotation cannot lower a lag
      `a` is declared with lag 0s, but its value has lag +5ms
      cause : input `q` at 2:7 is declared with lag +5ms
      hint  : declare `a` with lag 5ms or later, or leave the annotation off
    |}];
  check (many ^ "let a : Panel[bar 1s, lag 1s] = q\nfeature f = a");
  [%expect {|
    t.hto:7:13: error: feature reads the future
      feature `f` has lag +1s, and a feature needs a lag of zero or less
      cause : input `q` at 2:7 is declared with lag +5ms
      hint  : shift `q` back by 5ms or more, in whole bars of 1s
      cause : `a` at 6:5 is declared with lag +1s
      hint  : the value has lag 5ms, so declare that or leave the annotation off
    |}]

let%expect_test "a late panel or universe input is named as the cause" =
  check (many ^ "feature f = q");
  [%expect {|
    t.hto:6:13: error: feature reads the future
      feature `f` has lag +5ms, and a feature needs a lag of zero or less
      cause : input `q` at 2:7 is declared with lag +5ms
      hint  : shift `q` back by 5ms or more, in whole bars of 1s
    |}];
  check (many ^ "feature f = shift(q, 1s) + late");
  [%expect {|
    t.hto:6:13: error: feature reads the future
      feature `f` has lag +5ms, and a feature needs a lag of zero or less
      cause : input `late` at 4:7 is declared with lag +5ms
      hint  : shift `late` back by 5ms or more, in whole bars of 1s
    |}]

let%expect_test "the program for many stocks checks" =
  check (read_file "../examples/many_stocks.hto");
  [%expect {|
    input mid : Panel[event, lag 0s]
    input flow : Panel[event, lag 0s]
    input index : Stream[event, lag 0s]
    let clock : Panel[bar 1s, lag 0s]
    let mid_1s : Panel[bar 1s, lag 0s]
    let ret_1s : Panel[bar 1s, lag 0s]
    let vol_60 : Panel[bar 1s, lag 0s]
    let flow_1s : Panel[bar 1s, lag 0s]
    let index_1s : Panel[bar 1s, lag 0s]
    let index_ret : Panel[bar 1s, lag 0s]
    feature momentum : Panel[bar 1s, lag 0s]
    feature imbalance : Panel[bar 1s, lag 0s]
    feature excess : Panel[bar 1s, lag 0s]
    label fwd_ret : Panel[bar 1s, lag 5s]
    let listed : Universe[bar 1s, lag 0s]
    let trades : Panel[bar 1s, lag 0s]
    let busy : Universe[bar 1s, lag 0s]
    let market : Stream[bar 1s, lag 0s]
    feature relative : Panel[bar 1s, lag 0s]
    feature vs_market : Panel[bar 1s, lag 0s]
    feature strength : Panel[bar 1s, lag 0s]
    |}]

(* --- across, and the functions that build a universe --- *)

let sections =
  "input p : Panel[bar 1s, lag 0ms]\ninput q : Panel[bar 1s, lag 5ms]\n\
   input e : Panel[event, lag 0ms]\ninput x : Stream[bar 1s, lag 0ms]\n\
   input u : Universe[bar 1s, lag 0ms]\ninput v : Universe[bar 1s, lag 2s]\n\
   input w : Universe[bar 1min, lag 0ms]\ninput k : Num\n"

let%expect_test "across compares the members of a universe and is as late as the later of the two" =
  check
    (sections
   ^ "let a = across(p, u, rank)\nlet b = across(p, u, demean)\nlet c = across(p, u, zscore)\n\
      let d = across(p, u, mean)\nlet f = across(p, u, sum)\nlet g = across(p, u, count)\n\
      let h = across(q, u, rank)\nlet i = across(p, v, rank)\nlet j = across(q, v, mean)\n\
      let l = across(p, shift(v, 2s), demean)\nlet m = across(lead(p, 3s), v, sum)\n\
      let n = p - across(p, u, mean)\n\
      feature o = across(rolling(p, 5s, trailing, mean), u, zscore)\n\
      label r = across(p, lead(u, 1s), rank)");
  [%expect {|
    input p : Panel[bar 1s, lag 0s]
    input q : Panel[bar 1s, lag 5ms]
    input e : Panel[event, lag 0s]
    input x : Stream[bar 1s, lag 0s]
    input u : Universe[bar 1s, lag 0s]
    input v : Universe[bar 1s, lag 2s]
    input w : Universe[bar 1min, lag 0s]
    input k : Num
    let a : Panel[bar 1s, lag 0s]
    let b : Panel[bar 1s, lag 0s]
    let c : Panel[bar 1s, lag 0s]
    let d : Stream[bar 1s, lag 0s]
    let f : Stream[bar 1s, lag 0s]
    let g : Stream[bar 1s, lag 0s]
    let h : Panel[bar 1s, lag 5ms]
    let i : Panel[bar 1s, lag 2s]
    let j : Stream[bar 1s, lag 2s]
    let l : Panel[bar 1s, lag 0s]
    let m : Stream[bar 1s, lag 3s]
    let n : Panel[bar 1s, lag 0s]
    feature o : Panel[bar 1s, lag 0s]
    label r : Panel[bar 1s, lag 1s]
    |}]

let%expect_test "present and top give a universe as late as their panel, and ever one that is never known" =
  check
    (sections
   ^ "let a = present(p)\nlet b = present(q)\nlet c = top(p, 100)\nlet d = top(q, 1)\n\
      let f = ever(p)\nlet g = present(bar(e, 1s, last))\n\
      let h = top(rolling(p, 30s, trailing, sum), 010)\nlet i = shift(ever(p), 60min)\n\
      let j = present(lead(p, 2s))\nlet l = ever(q)\n\
      feature m = across(p, present(p), demean)\nfeature n = across(p, top(p, 3), rank)\n\
      label o = across(p, ever(p), mean)");
  [%expect {|
    input p : Panel[bar 1s, lag 0s]
    input q : Panel[bar 1s, lag 5ms]
    input e : Panel[event, lag 0s]
    input x : Stream[bar 1s, lag 0s]
    input u : Universe[bar 1s, lag 0s]
    input v : Universe[bar 1s, lag 2s]
    input w : Universe[bar 1min, lag 0s]
    input k : Num
    let a : Universe[bar 1s, lag 0s]
    let b : Universe[bar 1s, lag 5ms]
    let c : Universe[bar 1s, lag 0s]
    let d : Universe[bar 1s, lag 5ms]
    let f : Universe[bar 1s, lag future]
    let g : Universe[bar 1s, lag 0s]
    let h : Universe[bar 1s, lag 0s]
    let i : Universe[bar 1s, lag future]
    let j : Universe[bar 1s, lag 2s]
    let l : Universe[bar 1s, lag future]
    feature m : Panel[bar 1s, lag 0s]
    feature n : Panel[bar 1s, lag 0s]
    label o : Stream[bar 1s, lag future]
    |}]

let%expect_test "a feature that leans on a late universe is refused, and the universe is the cause" =
  check (sections ^ "feature f = across(p, v, rank)");
  [%expect {|
    t.hto:9:13: error: feature reads the future
      feature `f` has lag +2s, and a feature needs a lag of zero or less
      cause : input `v` at 6:7 is declared with lag +2s
      hint  : shift `v` back by 2s or more, in whole bars of 1s
    |}];
  check (sections ^ "feature f = across(p, ever(p), demean)");
  [%expect {|
    t.hto:9:13: error: feature reads the future
      feature `f` has lag `future`, and a feature needs a lag of zero or less
      cause : ever(...) at 9:23 uses the whole sample
      hint  : use `present`, which lists the symbols that have a value at each bar
    |}];
  check (sections ^ "feature f = across(p, lead(u, 1s), mean)");
  [%expect {|
    t.hto:9:13: error: feature reads the future
      feature `f` has lag +1s, and a feature needs a lag of zero or less
      cause : lead(..., 1s) at 9:23 adds +1s
      hint  : shift the result back by 1s, or make this a `label`
    |}];
  check (sections ^ "feature f = across(q, v, rank)");
  [%expect {|
    t.hto:9:13: error: feature reads the future
      feature `f` has lag +2s, and a feature needs a lag of zero or less
      cause : input `v` at 6:7 is declared with lag +2s
      hint  : shift `v` back by 2s or more, in whole bars of 1s
    |}];
  check (sections ^ "feature f = across(lead(p, 2s), v, rank)");
  [%expect {|
    t.hto:9:13: error: feature reads the future
      feature `f` has lag +2s, and a feature needs a lag of zero or less
      cause : lead(..., 2s) at 9:20 adds +2s
      hint  : shift the result back by 2s, or make this a `label`
      cause : input `v` at 6:7 is declared with lag +2s
      hint  : shift `v` back by 2s or more, in whole bars of 1s
    |}];
  check (sections ^ "feature f = across(p, present(lead(p, 1s)), sum)");
  [%expect {|
    t.hto:9:13: error: feature reads the future
      feature `f` has lag +1s, and a feature needs a lag of zero or less
      cause : lead(..., 1s) at 9:31 adds +1s
      hint  : shift the result back by 1s, or make this a `label`
    |}];
  check (sections ^ "feature f = across(p, top(rolling(p, 4s, centred, mean), 5), rank)");
  [%expect {|
    t.hto:9:13: error: feature reads the future
      feature `f` has lag +2s, and a feature needs a lag of zero or less
      cause : rolling(..., 4s, centred, ...) at 9:27 adds +2s
      hint  : use `trailing`, or shift the input back by 2s
    |}];
  check (sections ^ "feature f = p - across(p, ever(p), mean)");
  [%expect {|
    t.hto:9:13: error: feature reads the future
      feature `f` has lag `future`, and a feature needs a lag of zero or less
      cause : ever(...) at 9:27 uses the whole sample
      hint  : use `present`, which lists the symbols that have a value at each bar
    |}];
  check (sections ^ "feature f = across(p, shift(ever(p), 60min), rank)");
  [%expect {|
    t.hto:9:13: error: feature reads the future
      feature `f` has lag `future`, and a feature needs a lag of zero or less
      cause : ever(...) at 9:29 uses the whole sample
      hint  : use `present`, which lists the symbols that have a value at each bar
    |}];
  check (sections ^ "feature f = across(q, ever(q), rank)");
  [%expect {|
    t.hto:9:13: error: feature reads the future
      feature `f` has lag `future`, and a feature needs a lag of zero or less
      cause : input `q` at 2:7 is declared with lag +5ms
      hint  : shift `q` back by 5ms or more, in whole bars of 1s
      cause : ever(...) at 9:23 uses the whole sample
      hint  : use `present`, which lists the symbols that have a value at each bar
    |}]

let%expect_test "across takes a panel, then a universe on the same bar grid, then a mode" =
  check (sections ^ "let a = across(x, u, rank)");
  [%expect {| t.hto:9:16: error: the first argument of `across` must be a panel, but this is a stream |}];
  check (sections ^ "let a = across(u, p, rank)");
  [%expect {| t.hto:9:16: error: the first argument of `across` must be a panel, but this is a universe |}];
  check (sections ^ "let a = across(p, p, rank)");
  [%expect {| t.hto:9:19: error: the second argument of `across` must be a universe, but this is a panel |}];
  check (sections ^ "let a = across(p, 1, rank)");
  [%expect {| t.hto:9:19: error: the second argument of `across` must be a universe, but this is a Num |}];
  check (sections ^ "let a = across(e, u, rank)");
  [%expect {| t.hto:9:9: error: the panel and the universe in `across` are on different grids, `event` and `bar 1s`: bring the panel to the universe's grid with `bar` first |}];
  check (sections ^ "let a = across(p, w, rank)");
  [%expect {| t.hto:9:9: error: the panel and the universe in `across` are on different grids, `bar 1s` and `bar 1min`: bring the panel to the universe's grid with `bar` first |}];
  check (sections ^ "let a = across(p, u, median)");
  [%expect {| t.hto:9:22: error: `median` is not an across mode: use `rank`, `demean`, `zscore`, `mean`, `sum` or `count` |}];
  check (sections ^ "let a = across(p, u, 1)");
  [%expect {| t.hto:9:22: error: the third argument of `across` must be an across mode: `rank`, `demean`, `zscore`, `mean`, `sum` or `count` |}];
  check (sections ^ "let a = across(p, u)");
  [%expect {| t.hto:9:9: error: `across` takes 3 arguments (a panel, a universe and an across mode), but got 2 |}];
  check (sections ^ "let a = across(p, u, rank, 1)");
  [%expect {| t.hto:9:9: error: `across` takes 3 arguments (a panel, a universe and an across mode), but got 4 |}];
  check (sections ^ "let a = across(nope, u, rank)");
  [%expect {| t.hto:9:16: error: unknown name `nope` |}];
  check (sections ^ "let a = across(p, x, median)");
  [%expect {| t.hto:9:19: error: the second argument of `across` must be a universe, but this is a stream |}];
  check (sections ^ "let a = across(e, w, median)");
  [%expect {| t.hto:9:9: error: the panel and the universe in `across` are on different grids, `event` and `bar 1min`: bring the panel to the universe's grid with `bar` first |}]

let%expect_test "a universe is built from a panel on a bar grid, and top needs a count" =
  check (sections ^ "let a = present(x)");
  [%expect {| t.hto:9:17: error: the first argument of `present` must be a panel, but this is a stream |}];
  check (sections ^ "let a = present(u)");
  [%expect {| t.hto:9:17: error: the first argument of `present` must be a panel, but this is a universe |}];
  check (sections ^ "let a = present(e)");
  [%expect {| t.hto:9:17: error: `present` needs a panel on a bar grid, and this one is on the event grid: use `bar` first |}];
  check (sections ^ "let a = top(e, 5)");
  [%expect {| t.hto:9:13: error: `top` needs a panel on a bar grid, and this one is on the event grid: use `bar` first |}];
  check (sections ^ "let a = ever(e)");
  [%expect {| t.hto:9:14: error: `ever` needs a panel on a bar grid, and this one is on the event grid: use `bar` first |}];
  check (sections ^ "let a = ever(x)");
  [%expect {| t.hto:9:14: error: the first argument of `ever` must be a panel, but this is a stream |}];
  check (sections ^ "let a = present(1)");
  [%expect {| t.hto:9:17: error: the first argument of `present` must be a panel, but this is a Num |}];
  check (sections ^ "let a = top(p)");
  [%expect {| t.hto:9:9: error: `top` takes 2 arguments (a panel and a count of symbols), but got 1 |}];
  check (sections ^ "let a = top(p, 0)");
  [%expect {| t.hto:9:16: error: the second argument of `top` must be a count of symbols: a whole number from 1 to 999999999, such as `100` |}];
  check (sections ^ "let a = top(p, 1.5)");
  [%expect {| t.hto:9:16: error: the second argument of `top` must be a count of symbols: a whole number from 1 to 999999999, such as `100` |}];
  check (sections ^ "let a = top(p, k)");
  [%expect {| t.hto:9:16: error: the second argument of `top` must be a count of symbols: a whole number from 1 to 999999999, such as `100` |}];
  check (sections ^ "let a = top(p, 5s)");
  [%expect {| t.hto:9:16: error: the second argument of `top` must be a count of symbols: a whole number from 1 to 999999999, such as `100` |}];
  check (sections ^ "let a = top(p, 5, 5)");
  [%expect {| t.hto:9:9: error: `top` takes 2 arguments (a panel and a count of symbols), but got 3 |}];
  check (sections ^ "let a = top(e, 0)");
  [%expect {| t.hto:9:13: error: `top` needs a panel on a bar grid, and this one is on the event grid: use `bar` first |}];
  check (sections ^ "let a = present()");
  [%expect {| t.hto:9:9: error: `present` takes 1 argument (a panel), but got 0 |}];
  check (sections ^ "let a = present(p, p)");
  [%expect {| t.hto:9:9: error: `present` takes 1 argument (a panel), but got 2 |}];
  check (sections ^ "let a = ever(p, 1)");
  [%expect {| t.hto:9:9: error: `ever` takes 1 argument (a panel), but got 2 |}]

let%expect_test "a universe that was built is still not a series" =
  check (sections ^ "let a = present(p) + 1");
  [%expect {| t.hto:9:9: error: a universe cannot be used in arithmetic |}];
  check (sections ^ "feature f = top(p, 5)");
  [%expect {| t.hto:9:13: error: a feature must be a stream or a panel, but this is a universe |}];
  check (sections ^ "let a = rolling(ever(p), 5s, trailing, sum)");
  [%expect {| t.hto:9:17: error: the first argument of `rolling` must be a stream or a panel, but this is a universe |}];
  check (sections ^ "let a : Panel[bar 1s, lag 0ms] = across(p, u, mean)");
  [%expect {| t.hto:9:9: error: `a` is declared as a panel, but its value is a stream |}];
  check (sections ^ "let a : Stream[bar 1s, lag 0ms] = across(p, u, rank)");
  [%expect {| t.hto:9:9: error: `a` is declared as a stream, but its value is a panel |}];
  check (sections ^ "let a : Universe[bar 1s, lag 0ms] = ever(p)");
  [%expect {|
    t.hto:9:9: error: an annotation cannot lower a lag
      `a` is declared with lag 0s, but its value has lag `future`
      cause : ever(...) at 9:37 uses the whole sample
      hint  : leave the annotation off: a declared lag cannot be `future`
    |}]

let%expect_test "the universe leak is rejected with exactly the text in its .expected file" =
  against_expected "leak_universe";
  [%expect {| leak_universe.hto is rejected exactly as leak_universe.expected says |}]

let%expect_test "when two arguments are wrong, the first one written is the one reported" =
  check (sections ^ "let a = across(nope, nowhere, rank)");
  [%expect {| t.hto:9:16: error: unknown name `nope` |}];
  check (sections ^ "let a = across(x, p, median)");
  [%expect {| t.hto:9:16: error: the first argument of `across` must be a panel, but this is a stream |}];
  check (sections ^ "let a = across(p, w, median)");
  [%expect {| t.hto:9:9: error: the panel and the universe in `across` are on different grids, `bar 1s` and `bar 1min`: bring the panel to the universe's grid with `bar` first |}];
  check (sections ^ "let a = top(x, 0)");
  [%expect {| t.hto:9:13: error: the first argument of `top` must be a panel, but this is a stream |}];
  check (sections ^ "let a = top(nope, 0)");
  [%expect {| t.hto:9:13: error: unknown name `nope` |}]

(* --- minmax --- *)

let%expect_test "an expanding minmax keeps the lag and a full-sample one is future" =
  check
    (inputs
   ^ "let a = minmax(x, expanding)\nlet b = minmax(late, expanding)\nlet c = minmax(x, full_sample)\n\
      let d = minmax(late, full_sample)\nlet e = shift(c, 5min)\nfeature f = minmax(x, expanding)\n\
      label g = minmax(x, full_sample)\nfeature h = minmax(zscore(x, expanding), expanding)");
  [%expect {|
    input x : Stream[event, lag 0s]
    input late : Stream[bar 1s, lag 5ms]
    let a : Stream[event, lag 0s]
    let b : Stream[bar 1s, lag 5ms]
    let c : Stream[event, lag future]
    let d : Stream[bar 1s, lag future]
    let e : Stream[event, lag future]
    feature f : Stream[event, lag 0s]
    label g : Stream[event, lag future]
    feature h : Stream[event, lag 0s]
    |}]

let%expect_test "a full-sample minmax cannot be a feature, however it is wrapped" =
  check (inputs ^ "feature f = minmax(x, full_sample)");
  [%expect {|
    t.hto:3:13: error: feature reads the future
      feature `f` has lag `future`, and a feature needs a lag of zero or less
      cause : minmax(..., full_sample) at 3:13 uses the whole sample
      hint  : use `expanding`
    |}];
  check (inputs ^ "feature f = shift(minmax(x, full_sample), 5min) * 2");
  [%expect {|
    t.hto:3:13: error: feature reads the future
      feature `f` has lag `future`, and a feature needs a lag of zero or less
      cause : minmax(..., full_sample) at 3:19 uses the whole sample
      hint  : use `expanding`
    |}];
  check (inputs ^ "feature f = rolling(minmax(x, full_sample), 1s, trailing, mean)");
  [%expect {|
    t.hto:3:13: error: feature reads the future
      feature `f` has lag `future`, and a feature needs a lag of zero or less
      cause : minmax(..., full_sample) at 3:21 uses the whole sample
      hint  : use `expanding`
    |}];
  check (inputs ^ "feature f = minmax(lead(x, 5s), expanding)");
  [%expect {|
    t.hto:3:13: error: feature reads the future
      feature `f` has lag +5s, and a feature needs a lag of zero or less
      cause : lead(..., 5s) at 3:20 adds +5s
      hint  : shift the result back by 5s, or make this a `label`
    |}]

let%expect_test "minmax checks its arguments" =
  check (inputs ^ "let a = minmax(x)");
  [%expect {| t.hto:3:9: error: `minmax` takes 2 arguments (a stream and a minmax mode), but got 1 |}];
  check (inputs ^ "let a = minmax(x, expanding, 1)");
  [%expect {| t.hto:3:9: error: `minmax` takes 2 arguments (a stream and a minmax mode), but got 3 |}];
  check (inputs ^ "let a = minmax(1, expanding)");
  [%expect {| t.hto:3:16: error: the first argument of `minmax` must be a stream or a panel, but this is a Num |}];
  check (inputs ^ "let a = minmax(x, rolling)");
  [%expect {| t.hto:3:19: error: `rolling` is not a minmax mode: use `expanding` or `full_sample` |}];
  check (inputs ^ "let a = minmax(x, 30s)");
  [%expect {| t.hto:3:19: error: the second argument of `minmax` must be a minmax mode: `expanding` or `full_sample` |}];
  check (inputs ^ "let a = minmax(5s, expanding)");
  [%expect {| t.hto:3:16: error: the first argument of `minmax` must be a stream or a panel, but this is a Duration |}]

let%expect_test "minmax of a panel is a panel, and of a universe is refused" =
  check
    "input p : Panel[bar 1s, lag 0ms]\ninput u : Universe[bar 1s, lag 0ms]\n\
     feature a = minmax(p, expanding)\nlabel b = minmax(p, full_sample)\n\
     feature c = across(minmax(p, expanding), u, mean)";
  [%expect {|
    input p : Panel[bar 1s, lag 0s]
    input u : Universe[bar 1s, lag 0s]
    feature a : Panel[bar 1s, lag 0s]
    label b : Panel[bar 1s, lag future]
    feature c : Stream[bar 1s, lag 0s]
    |}];
  check "input u : Universe[bar 1s, lag 0ms]\nlet a = minmax(u, expanding)";
  [%expect {| t.hto:2:16: error: the first argument of `minmax` must be a stream or a panel, but this is a universe |}];
  check "input p : Panel[bar 1s, lag 0ms]\nfeature a = minmax(p, full_sample)";
  [%expect {|
    t.hto:2:13: error: feature reads the future
      feature `a` has lag `future`, and a feature needs a lag of zero or less
      cause : minmax(..., full_sample) at 2:13 uses the whole sample
      hint  : use `expanding`
    |}]

let%expect_test "the leak of the published strategies is refused as its file says" =
  against_expected "leak_minmax";
  [%expect {| leak_minmax.hto is rejected exactly as leak_minmax.expected says |}]

let%expect_test "the stochastic RSI of a published library is refused as its file says" =
  against_expected "leak_stochrsi";
  [%expect {| leak_stochrsi.hto is rejected exactly as leak_stochrsi.expected says |}]

let%expect_test "paired relates two series over a window, as late as the later of them" =
  check (inputs ^ "let a = paired(x, shift(x, 1s), 10s, trailing, cov)");
  [%expect {|
    input x : Stream[event, lag 0s]
    input late : Stream[bar 1s, lag 5ms]
    let a : Stream[event, lag 0s]
    |}];
  check (inputs ^ "let a = paired(late, shift(late, 2s), 2s, trailing, beta, 3)");
  [%expect {|
    input x : Stream[event, lag 0s]
    input late : Stream[bar 1s, lag 5ms]
    let a : Stream[bar 1s, lag 5ms]
    |}];
  check (inputs ^ "feature f = paired(x, lead(x, 2s), 10s, trailing, corr)");
  [%expect {|
    t.hto:3:13: error: feature reads the future
      feature `f` has lag +2s, and a feature needs a lag of zero or less
      cause : lead(..., 2s) at 3:23 adds +2s
      hint  : shift the result back by 2s, or make this a `label`
    |}];
  check (inputs ^ "feature f = paired(shift(x, 5s), x, 10s, centred, corr)");
  [%expect {|
    t.hto:3:13: error: feature reads the future
      feature `f` has lag +5s, and a feature needs a lag of zero or less
      cause : paired(..., 10s, centred, ...) at 3:13 adds +5s
      hint  : use `trailing`, or shift the inputs back by 5s
    |}];
  check (inputs ^ "feature f = paired(shift(late, 3s), shift(late, 4s), 4s, centred, beta)");
  [%expect {|
    input x : Stream[event, lag 0s]
    input late : Stream[bar 1s, lag 5ms]
    feature f : Stream[bar 1s, lag -995ms]
    |}]

let%expect_test "what paired refuses" =
  check (inputs ^ "let a = paired(x, late, 10s, trailing, corr)");
  [%expect {| t.hto:3:9: error: the two series of `paired` are on different grids, `event` and `bar 1s`: bring them to one grid with `bar` or `asof` first |}];
  check (inputs ^ "let a = paired(x, x, 10s, trailing)");
  [%expect {| t.hto:3:9: error: `paired` takes 5 or 6 arguments (two streams, a window, a window mode, a pair aggregation and an optional minimum count), but got 4 |}];
  check (inputs ^ "let a = paired(x, x, 10s, trailing, mean)");
  [%expect {| t.hto:3:37: error: `mean` is not a pair aggregation: use `cov`, `corr` or `beta` |}];
  check (inputs ^ "let a = paired(x, 1, 10s, trailing, cov)");
  [%expect {| t.hto:3:19: error: the second argument of `paired` must be a stream or a panel, but this is a Num |}];
  check (inputs ^ "let a = paired(late, late, 1500ms, trailing, cov)");
  [%expect {| t.hto:3:28: error: on grid `bar 1s`, the window in `paired` must be a whole number of bars, but 1500ms is not |}];
  check (inputs ^ "let a = paired(x, x, 10s, trailing, cov, 0)");
  [%expect {| t.hto:3:42: error: the sixth argument of `paired` must be a minimum count: a whole number from 1 to 999999999, such as `10` |}];
  check (inputs ^ "let a = paired(x, x, 0s, trailing, cov)");
  [%expect {| t.hto:3:22: error: the window in `paired` must be longer than zero |}];
  check (inputs ^ "let a = paired(x, x, 10s, both, cov)");
  [%expect {| t.hto:3:27: error: `both` is not a window mode: use `trailing` or `centred` |}]
