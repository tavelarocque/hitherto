(* Expect tests for the lexer. Each test prints tokens as
   "line:col TOKEN", or the error the lexer raised. *)

let lex src = Hitherto.Lexer.tokens ~file:"t.hto" src

let dump src =
  match lex src with
  | Ok toks ->
      List.iter
        (fun (t, (l : Hitherto.Loc.t)) ->
          Printf.printf "%d:%d %s\n" l.start.line l.start.col
            (Hitherto.Token.to_string t))
        toks
  | Error (l, msg) -> Printf.printf "%s: error: %s\n" (Hitherto.Loc.to_string l) msg

let read_file path =
  let ic = open_in_bin path in
  Fun.protect
    ~finally:(fun () -> close_in ic)
    (fun () -> really_input_string ic (in_channel_length ic))

let%expect_test "every kind of token" =
  dump "input let feature label Stream Num Duration event bar lag";
  [%expect {|
    1:1 INPUT
    1:7 LET
    1:11 FEATURE
    1:19 LABEL
    1:25 STREAM
    1:32 NUM
    1:36 DURATION_KW
    1:45 EVENT
    1:51 BAR
    1:55 LAG
    1:58 EOF
    |}];
  dump "x 1 1s : = , ( ) [ ] + - * /";
  [%expect {|
    1:1 IDENT x
    1:3 NUMBER 1
    1:5 DURATION 1000000000
    1:8 COLON
    1:10 EQUALS
    1:12 COMMA
    1:14 LPAREN
    1:16 RPAREN
    1:18 LBRACKET
    1:20 RBRACKET
    1:22 PLUS
    1:24 MINUS
    1:26 STAR
    1:28 SLASH
    1:29 EOF
    |}]

let%expect_test "durations become nanoseconds" =
  dump "1ns 1us 1ms 1s 1min 500ms 0ms 90s";
  [%expect {|
    1:1 DURATION 1
    1:5 DURATION 1000
    1:9 DURATION 1000000
    1:13 DURATION 1000000000
    1:16 DURATION 60000000000
    1:21 DURATION 500000000
    1:27 DURATION 0
    1:31 DURATION 90000000000
    1:34 EOF
    |}]

let%expect_test "keywords are whole words only" =
  dump "bar barn lag lagged Stream stream event events Num number let letter";
  [%expect {|
    1:1 BAR
    1:5 IDENT barn
    1:10 LAG
    1:14 IDENT lagged
    1:21 STREAM
    1:28 IDENT stream
    1:35 EVENT
    1:41 IDENT events
    1:48 NUM
    1:52 IDENT number
    1:59 LET
    1:63 IDENT letter
    1:69 EOF
    |}]

let%expect_test "names may contain digits and underscores" =
  dump "mid_1s _x x1 ret_1s a_b_c";
  [%expect {|
    1:1 IDENT mid_1s
    1:8 IDENT _x
    1:11 IDENT x1
    1:14 IDENT ret_1s
    1:21 IDENT a_b_c
    1:26 EOF
    |}]

let%expect_test "numbers keep their text" =
  dump "1 0 42 0.5 3.14 007";
  [%expect {|
    1:1 NUMBER 1
    1:3 NUMBER 0
    1:5 NUMBER 42
    1:8 NUMBER 0.5
    1:12 NUMBER 3.14
    1:17 NUMBER 007
    1:20 EOF
    |}]

let%expect_test "a minus sign is its own token" =
  dump "x-1 -5ms a - b";
  [%expect {|
    1:1 IDENT x
    1:2 MINUS
    1:3 NUMBER 1
    1:5 MINUS
    1:6 DURATION 5000000
    1:10 IDENT a
    1:12 MINUS
    1:14 IDENT b
    1:15 EOF
    |}]

let%expect_test "lines, columns and comments" =
  dump "# a comment line\nlet x = 1  # trailing comment\n\n  feature y = x\n";
  [%expect {|
    2:1 LET
    2:5 IDENT x
    2:7 EQUALS
    2:9 NUMBER 1
    4:3 FEATURE
    4:11 IDENT y
    4:13 EQUALS
    4:15 IDENT x
    5:1 EOF
    |}]

let%expect_test "tabs and carriage returns are whitespace" =
  dump "let\tx\r\n=\t1";
  [%expect {|
    1:1 LET
    1:5 IDENT x
    2:1 EQUALS
    2:3 NUMBER 1
    2:4 EOF
    |}]

let%expect_test "stop is one past the last character" =
  (match lex "ab  cde" with
  | Ok toks ->
      List.iter
        (fun (t, (l : Hitherto.Loc.t)) ->
          Printf.printf "%s from %d:%d to %d:%d\n" (Hitherto.Token.to_string t)
            l.start.line l.start.col l.stop.line l.stop.col)
        toks
  | Error _ -> print_endline "error");
  [%expect {|
    IDENT ab from 1:1 to 1:3
    IDENT cde from 1:5 to 1:8
    EOF from 1:8 to 1:8
    |}]

let%expect_test "empty input is a single EOF" =
  dump "";
  [%expect {| 1:1 EOF |}];
  dump "   \n  # only a comment";
  [%expect {| 2:19 EOF |}]

let%expect_test "a fractional duration is rejected" =
  dump "let w = 1.5s";
  [%expect {| t.hto:1:9: error: a duration must be a whole number of its unit; write 1500ms, not 1.5s |}]

let%expect_test "an unknown unit is rejected" =
  dump "shift(x, 5sec)";
  [%expect {| t.hto:1:10: error: unknown duration unit `sec`; expected ns, us, ms, s or min |}];
  dump "1e5";
  [%expect {| t.hto:1:1: error: unknown duration unit `e5`; expected ns, us, ms, s or min |}]

let%expect_test "an unexpected character is rejected where it stands" =
  dump "let x = 1\nlet y = x @ 2";
  [%expect {| t.hto:2:11: error: unexpected character `@` |}];
  dump "x . y";
  [%expect {| t.hto:1:3: error: unexpected character `.` |}]

let%expect_test "durations that do not fit in 64 bits are rejected" =
  dump "9223372036s";
  [%expect {|
    1:1 DURATION 9223372036000000000
    1:12 EOF
    |}];
  dump "9223372037s";
  [%expect {| t.hto:1:1: error: duration is too large |}];
  dump "9223372036854775807ns";
  [%expect {|
    1:1 DURATION 9223372036854775807
    1:22 EOF
    |}];
  dump "9223372036854775808ns";
  [%expect {| t.hto:1:1: error: duration is too large |}];
  dump "99999999999999999999999ms";
  [%expect {| t.hto:1:1: error: duration is too large |}]

let%expect_test "the example programs lex without error" =
  List.iter
    (fun name ->
      match lex (read_file ("../examples/" ^ name)) with
      | Ok toks -> Printf.printf "%s: %d tokens\n" name (List.length toks)
      | Error (l, msg) ->
          Printf.printf "%s: error at %d:%d: %s\n" name l.start.line l.start.col msg)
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
    pipeline.hto: 110 tokens
    pipeline_carry.hto: 119 tokens
    pipeline_fill.hto: 129 tokens
    pipeline_enough.hto: 136 tokens
    many_stocks.hto: 242 tokens
    leak_window.hto: 110 tokens
    leak_bar.hto: 123 tokens
    leak_zscore.hto: 106 tokens
    leak_universe.hto: 53 tokens
    leak_minmax.hto: 60 tokens
    leak_stochrsi.hto: 30 tokens
    whole_day_universe.hto: 163 tokens
    |}]

let%expect_test "line 5 of the target program" =
  dump "let ret_1s  = mid_1s / shift(mid_1s, 1s) - 1";
  [%expect {|
    1:1 LET
    1:5 IDENT ret_1s
    1:13 EQUALS
    1:15 IDENT mid_1s
    1:22 SLASH
    1:24 IDENT shift
    1:29 LPAREN
    1:30 IDENT mid_1s
    1:36 COMMA
    1:38 DURATION 1000000000
    1:40 RPAREN
    1:42 MINUS
    1:44 NUMBER 1
    1:45 EOF
    |}]

let%expect_test "Panel and Universe are type keywords, and only with a capital" =
  dump "Panel Universe panel universe Panels Universe_ Stream";
  [%expect {|
    1:1 PANEL
    1:7 UNIVERSE
    1:16 IDENT panel
    1:22 IDENT universe
    1:31 IDENT Panels
    1:38 IDENT Universe_
    1:48 STREAM
    1:54 EOF
    |}]
