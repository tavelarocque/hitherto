(* Expect tests for expressions and for the let, feature and label
   declarations.

   Three views of a parsed program are used:
   [shape] prints each expression fully bracketed, so grouping is explicit;
   [print] prints the canonical source text;
   [tree] prints the tree with the source span of every node. *)

open Hitherto

let parse src = Parse.program ~file:"t.hto" src

let report (l, msg) = Printf.printf "%s: error: %s\n" (Loc.to_string l) msg

(* A fully bracketed rendering written here, independently of Print. *)
let rec bracketed (e : Ast.expr) : string =
  match e.v with
  | Number s -> s
  | Duration d -> Duration.to_string d
  | Var x -> x
  | Neg a -> "(neg " ^ bracketed a ^ ")"
  | Binop (op, a, b) ->
      let symbol = match op with Add -> "+" | Sub -> "-" | Mul -> "*" | Div -> "/" in
      Printf.sprintf "(%s %s %s)" symbol (bracketed a) (bracketed b)
  | Call (f, args) -> String.concat " " (("(call " ^ f.v) :: List.map bracketed args) ^ ")"

let body (d : Ast.decl) : Ast.expr option =
  match d.v with
  | Input _ -> None
  | Let (_, _, e) | Feature (_, e) | Label (_, e) -> Some e

(* Each test line is an expression; it is wrapped in `let v = ...`. *)
let shape exprs =
  List.iter
    (fun text ->
      match parse ("let v = " ^ text) with
      | Ok [ d ] -> (
          match body d with
          | Some e -> Printf.printf "%-28s %s\n" text (bracketed e)
          | None -> print_endline "no body")
      | Ok _ -> print_endline "expected one declaration"
      | Error e -> report e)
    exprs

let print src =
  match parse src with Ok p -> print_string (Print.program_to_string p) | Error e -> report e

let tree src =
  match parse src with Ok p -> print_string (Print.program_with_locs p) | Error e -> report e

let read_file path =
  let ic = open_in_bin path in
  Fun.protect
    ~finally:(fun () -> close_in ic)
    (fun () -> really_input_string ic (in_channel_length ic))

let%expect_test "multiplication and division bind tighter than plus and minus" =
  shape [ "a + b * c"; "a * b + c"; "a - b / c"; "a / b - c"; "a + b * c - d / e" ];
  [%expect {|
    a + b * c                    (+ a (* b c))
    a * b + c                    (+ (* a b) c)
    a - b / c                    (- a (/ b c))
    a / b - c                    (- (/ a b) c)
    a + b * c - d / e            (- (+ a (* b c)) (/ d e))
    |}]

let%expect_test "operators of equal strength group to the left" =
  shape [ "a - b - c"; "a / b / c"; "a - b + c"; "a / b * c"; "a + b + c + d" ];
  [%expect {|
    a - b - c                    (- (- a b) c)
    a / b / c                    (/ (/ a b) c)
    a - b + c                    (+ (- a b) c)
    a / b * c                    (* (/ a b) c)
    a + b + c + d                (+ (+ (+ a b) c) d)
    |}]

let%expect_test "a leading minus binds tighter than any binary operator" =
  shape [ "-a * b"; "-a - b"; "a - -b"; "a * -b"; "- -a"; "-(a + b)"; "-f(x)"; "-1"; "-5ms" ];
  [%expect {|
    -a * b                       (* (neg a) b)
    -a - b                       (- (neg a) b)
    a - -b                       (- a (neg b))
    a * -b                       (* a (neg b))
    - -a                         (neg (neg a))
    -(a + b)                     (neg (+ a b))
    -f(x)                        (neg (call f x))
    -1                           (neg 1)
    -5ms                         (neg 5ms)
    |}]

let%expect_test "parentheses override the default grouping" =
  shape [ "(a + b) * c"; "a - (b - c)"; "a / (b * c)"; "((a))"; "(a) + (b)" ];
  [%expect {|
    (a + b) * c                  (* (+ a b) c)
    a - (b - c)                  (- a (- b c))
    a / (b * c)                  (/ a (* b c))
    ((a))                        a
    (a) + (b)                    (+ a b)
    |}]

let%expect_test "calls take zero or more expressions" =
  shape
    [ "f()"; "f(x)"; "bar(mid, 1s, last)"; "f(g(x), h(1, 2s))";
      "rolling(a + b, 10s, centred, mean)"; "f(-x, (y))" ];
  [%expect {|
    f()                          (call f)
    f(x)                         (call f x)
    bar(mid, 1s, last)           (call bar mid 1s last)
    f(g(x), h(1, 2s))            (call f (call g x) (call h 1 2s))
    rolling(a + b, 10s, centred, mean) (call rolling (+ a b) 10s centred mean)
    f(-x, (y))                   (call f (neg x) y)
    |}]

let%expect_test "numbers keep their text and durations are canonical" =
  shape [ "007"; "0.50"; "60s"; "1500ms"; "0ms" ];
  [%expect {|
    007                          007
    0.50                         0.50
    60s                          1min
    1500ms                       1500ms
    0ms                          0s
    |}]

let%expect_test "the printer adds parentheses only where the tree needs them" =
  print
    "let a = (a + b) + c\nlet b = a + (b + c)\nlet c = (a * b) + c\nlet d = a * (b + c)\n\
     let e = a - (b - c)\nlet f = (a - b) - c\nlet g = -(a + b)\nlet h = -(a * b)\n\
     let i = (-a) * b\nlet j = -(-a)\nlet k = a / (b / c)\nlet l = ((f((x))))\n";
  [%expect {|
    let a = a + b + c
    let b = a + (b + c)
    let c = a * b + c
    let d = a * (b + c)
    let e = a - (b - c)
    let f = a - b - c
    let g = -(a + b)
    let h = -(a * b)
    let i = -a * b
    let j = --a
    let k = a / (b / c)
    let l = f(x)
    |}]

let%expect_test "spacing is normalised" =
  print "let   x=a+b*  c\nfeature y   =f( a ,b )\nlabel   z   =   -  a";
  [%expect {|
    let x = a + b * c
    feature y = f(a, b)
    label z = -a
    |}]

let%expect_test "a span covers the full text of its expression, parentheses included" =
  tree "let v = (a + b) * f(x)";
  [%expect {|
    let v = (a + b) * f(x)
      decl 1:1-1:23
      name 1:5-1:6
      expr 1:9-1:23 binop *
        expr 1:9-1:16 binop +
          expr 1:10-1:11 var a
          expr 1:14-1:15 var b
        expr 1:19-1:23 call f 1:19-1:20
          expr 1:21-1:22 var x
    |}]

let%expect_test "an operator's span runs from its left operand to its right operand" =
  tree "let v = a + b * c";
  [%expect {|
    let v = a + b * c
      decl 1:1-1:18
      name 1:5-1:6
      expr 1:9-1:18 binop +
        expr 1:9-1:10 var a
        expr 1:13-1:18 binop *
          expr 1:13-1:14 var b
          expr 1:17-1:18 var c
    |}]

let%expect_test "each declaration form" =
  tree "let a = 1\nlet b : Stream[bar 1s, lag 0ms] = x\nfeature c = x\nlabel d = lead(x, 5s)";
  [%expect {|
    let a = 1
      decl 1:1-1:10
      name 1:5-1:6
      expr 1:9-1:10 number 1
    let b : Stream[bar 1s, lag 0s] = x
      decl 2:1-2:36
      name 2:5-2:6
      type 2:9-2:32
      expr 2:35-2:36 var x
    feature c = x
      decl 3:1-3:14
      name 3:9-3:10
      expr 3:13-3:14 var x
    label d = lead(x, 5s)
      decl 4:1-4:22
      name 4:7-4:8
      expr 4:11-4:22 call lead 4:11-4:15
        expr 4:16-4:17 var x
        expr 4:19-4:21 duration 5s
    |}]

let%expect_test "an expression that stops early" =
  print "let x =";
  [%expect {| t.hto:1:8: error: syntax error: unexpected end of file |}];
  print "let x = a +";
  [%expect {| t.hto:1:12: error: syntax error: unexpected end of file |}];
  print "let x = (a";
  [%expect {| t.hto:1:11: error: syntax error: unexpected end of file |}];
  print "let x = f(a,";
  [%expect {| t.hto:1:13: error: syntax error: unexpected end of file |}];
  print "let x = -";
  [%expect {| t.hto:1:10: error: syntax error: unexpected end of file |}]

let%expect_test "a token that cannot continue the expression" =
  print "let x = a b";
  [%expect {| t.hto:1:11: error: syntax error: unexpected `b` |}];
  print "let x = 1 2";
  [%expect {| t.hto:1:11: error: syntax error: unexpected `2` |}];
  print "let x = a)";
  [%expect {| t.hto:1:10: error: syntax error: unexpected `)` |}];
  print "let x = * a";
  [%expect {| t.hto:1:9: error: syntax error: unexpected `*` |}];
  print "let x = a + * b";
  [%expect {| t.hto:1:13: error: syntax error: unexpected `*` |}];
  print "let x = f(a,)";
  [%expect {| t.hto:1:13: error: syntax error: unexpected `)` |}];
  print "let x = f(,a)";
  [%expect {| t.hto:1:11: error: syntax error: unexpected `,` |}];
  print "let x = f(a b)";
  [%expect {| t.hto:1:13: error: syntax error: unexpected `b` |}];
  print "let x = bar + 1";
  [%expect {| t.hto:1:13: error: syntax error: unexpected `+` |}];
  print "let x = lag";
  [%expect {| t.hto:1:9: error: syntax error: unexpected `lag` |}]

let%expect_test "a malformed declaration" =
  print "let = 1";
  [%expect {| t.hto:1:5: error: syntax error: unexpected `=` |}];
  print "let x 1";
  [%expect {| t.hto:1:7: error: syntax error: unexpected `1` |}];
  print "feature x : Num = 1";
  [%expect {| t.hto:1:11: error: syntax error: unexpected `:` |}];
  print "let x : = 1";
  [%expect {| t.hto:1:9: error: syntax error: unexpected `=` |}];
  print "let x = 1 let";
  [%expect {| t.hto:1:14: error: syntax error: unexpected end of file |}];
  print "x = 1";
  [%expect {| t.hto:1:1: error: syntax error: unexpected `x` |}]

let%expect_test "the target program parses and prints back" =
  print (read_file "../examples/pipeline.hto");
  [%expect {|
    input mid : Stream[event, lag 0s]
    input flow : Stream[event, lag 0s]
    let mid_1s = bar(mid, 1s, last)
    let ret_1s = mid_1s / shift(mid_1s, 1s) - 1
    let vol_60 = rolling(ret_1s, 1min, trailing, std)
    let flow_1s = bar(flow, 1s, sum)
    feature momentum = rolling(ret_1s, 30s, trailing, mean) / vol_60
    feature imbalance = rolling(flow_1s, 10s, trailing, sum)
    label fwd_ret = lead(mid_1s, 5s) / mid_1s - 1
    |}]

let%expect_test "every example gives the same tree after printing and parsing again" =
  let strip_spans p =
    (* Compare shapes only: locations differ once the text is reprinted. *)
    List.map
      (fun (d : Ast.decl) ->
        (Print.decl_to_string d, Option.map bracketed (body d)))
      p
  in
  List.iter
    (fun name ->
      match parse (read_file ("../examples/" ^ name)) with
      | Error e -> report e
      | Ok p1 -> (
          match parse (Print.program_to_string p1) with
          | Error e -> report e
          | Ok p2 ->
              Printf.printf "%s: %d declarations, same after a round trip: %b\n" name
                (List.length p1)
                (strip_spans p1 = strip_spans p2)))
    [
      "pipeline.hto";
      "pipeline_carry.hto";
      "pipeline_fill.hto";
      "pipeline_enough.hto";
      "many_stocks.hto";
      "leak_window.hto";
      "leak_bar.hto";
      "leak_zscore.hto";
      "leak_universe.hto";
      "leak_minmax.hto";
      "leak_stochrsi.hto";
      "whole_day_universe.hto";
    ];
  [%expect {|
    pipeline.hto: 9 declarations, same after a round trip: true
    pipeline_carry.hto: 10 declarations, same after a round trip: true
    pipeline_fill.hto: 10 declarations, same after a round trip: true
    pipeline_enough.hto: 11 declarations, same after a round trip: true
    many_stocks.hto: 21 declarations, same after a round trip: true
    leak_window.hto: 9 declarations, same after a round trip: true
    leak_bar.hto: 10 declarations, same after a round trip: true
    leak_zscore.hto: 9 declarations, same after a round trip: true
    leak_universe.hto: 5 declarations, same after a round trip: true
    leak_minmax.hto: 4 declarations, same after a round trip: true
    leak_stochrsi.hto: 2 declarations, same after a round trip: true
    whole_day_universe.hto: 14 declarations, same after a round trip: true
    |}]
