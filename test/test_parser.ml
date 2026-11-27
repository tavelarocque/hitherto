(* Expect tests for declarations, types and duration spelling.
   Expressions are tested in test_expr.ml. [show] prints the program
   back with the source span of each part, or the error. *)

let show src =
  match Hitherto.Parse.program ~file:"t.hto" src with
  | Ok p -> print_string (Hitherto.Print.program_with_locs p)
  | Error (l, msg) -> Printf.printf "%s: error: %s\n" (Hitherto.Loc.to_string l) msg

let%expect_test "durations print in their canonical spelling" =
  List.iter
    (fun ns -> Printf.printf "%Ld -> %s\n" ns (Hitherto.Duration.to_string ns))
    [ 0L; 1L; 999L; 1_000L; 1_000_000L; 1_500_000_000L; 1_000_000_000L;
      60_000_000_000L; 90_000_000_000L; 3_600_000_000_000L; -5_000_000L;
      -60_000_000_000L; Int64.max_int; Int64.min_int ];
  [%expect {|
    0 -> 0s
    1 -> 1ns
    999 -> 999ns
    1000 -> 1us
    1000000 -> 1ms
    1500000000 -> 1500ms
    1000000000 -> 1s
    60000000000 -> 1min
    90000000000 -> 90s
    3600000000000 -> 60min
    -5000000 -> -5ms
    -60000000000 -> -1min
    9223372036854775807 -> 9223372036854775807ns
    -9223372036854775808 -> -9223372036854775808ns
    |}]

let%expect_test "each kind of type" =
  show "input a : Num";
  [%expect {|
    input a : Num
      decl 1:1-1:14
      name 1:7-1:8
      type 1:11-1:14
    |}];
  show "input b : Duration";
  [%expect {|
    input b : Duration
      decl 1:1-1:19
      name 1:7-1:8
      type 1:11-1:19
    |}];
  show "input c : Stream[event, lag 0ms]";
  [%expect {|
    input c : Stream[event, lag 0s]
      decl 1:1-1:33
      name 1:7-1:8
      type 1:11-1:33
    |}];
  show "input d : Stream[bar 1s, lag 0ms]";
  [%expect {|
    input d : Stream[bar 1s, lag 0s]
      decl 1:1-1:34
      name 1:7-1:8
      type 1:11-1:34
    |}]

let%expect_test "a declared lag may carry a sign" =
  show "input a : Stream[event, lag -5ms]";
  [%expect {|
    input a : Stream[event, lag -5ms]
      decl 1:1-1:34
      name 1:7-1:8
      type 1:11-1:34
    |}];
  show "input b : Stream[event, lag +5ms]";
  [%expect {|
    input b : Stream[event, lag 5ms]
      decl 1:1-1:34
      name 1:7-1:8
      type 1:11-1:34
    |}];
  show "input c : Stream[bar 60s, lag - 1500ms]";
  [%expect {|
    input c : Stream[bar 1min, lag -1500ms]
      decl 1:1-1:40
      name 1:7-1:8
      type 1:11-1:40
    |}]

let%expect_test "spacing, comments and line breaks do not change the tree" =
  show
    "# two inputs\ninput mid  : Stream[event, lag 0ms]   # ticks\n\n\
     input\n  flow\n  :\n  Stream[ bar 1s ,\n          lag 2ms ]\n";
  [%expect {|
    input mid : Stream[event, lag 0s]
      decl 2:1-2:36
      name 2:7-2:10
      type 2:14-2:36
    input flow : Stream[bar 1s, lag 2ms]
      decl 4:1-8:20
      name 5:3-5:7
      type 7:3-8:20
    |}]

let%expect_test "no spaces are needed around punctuation" =
  show "input w:Stream[bar 1s,lag-5ms]";
  [%expect {|
    input w : Stream[bar 1s, lag -5ms]
      decl 1:1-1:31
      name 1:7-1:8
      type 1:9-1:31
    |}]

let%expect_test "an empty program is valid" =
  show "";
  [%expect {||}];
  show "  # nothing here\n";
  [%expect {||}]

let%expect_test "printing and parsing again gives the same program" =
  let src =
    "input mid  : Stream[event, lag 0ms]\ninput k:Num\n\
     input f : Stream[bar 60s, lag -1500ms]\ninput w : Duration\n"
  in
  (match Hitherto.Parse.program ~file:"t.hto" src with
  | Error _ -> print_endline "first parse failed"
  | Ok p1 -> (
      let printed = Hitherto.Print.program_to_string p1 in
      print_string printed;
      match Hitherto.Parse.program ~file:"t.hto" printed with
      | Error _ -> print_endline "second parse failed"
      | Ok p2 ->
          Printf.printf "same text after a second round: %b\n"
            (String.equal printed (Hitherto.Print.program_to_string p2))));
  [%expect {|
    input mid : Stream[event, lag 0s]
    input k : Num
    input f : Stream[bar 1min, lag -1500ms]
    input w : Duration
    same text after a second round: true
    |}]

let%expect_test "a missing piece is reported at the token that follows it" =
  show "input x Num";
  [%expect {| t.hto:1:9: error: syntax error: unexpected `Num` |}];
  show "input : Num";
  [%expect {| t.hto:1:7: error: syntax error: unexpected `:` |}];
  show "input x : Stream[event lag 0s]";
  [%expect {| t.hto:1:24: error: syntax error: unexpected `lag` |}];
  show "input x : Stream[bar, lag 0s]";
  [%expect {| t.hto:1:21: error: syntax error: unexpected `,` |}];
  show "input x : Stream[event, 0s]";
  [%expect {| t.hto:1:25: error: syntax error: unexpected `0s` |}];
  show "input x : Stream event, lag 0s]";
  [%expect {| t.hto:1:18: error: syntax error: unexpected `event` |}]

let%expect_test "running out of input is reported at the end of the file" =
  show "input";
  [%expect {| t.hto:1:6: error: syntax error: unexpected end of file |}];
  show "input x :";
  [%expect {| t.hto:1:10: error: syntax error: unexpected end of file |}];
  show "input x : Stream[event, lag 0s";
  [%expect {| t.hto:1:31: error: syntax error: unexpected end of file |}];
  show "input x : Stream[event, lag 0s\n\n";
  [%expect {| t.hto:3:1: error: syntax error: unexpected end of file |}]

let%expect_test "an extra token is reported where it stands" =
  show "input x : Num Num";
  [%expect {| t.hto:1:15: error: syntax error: unexpected `Num` |}];
  show "input x : Num ]";
  [%expect {| t.hto:1:15: error: syntax error: unexpected `]` |}];
  show "input x : Stream[event, lag 0s]]";
  [%expect {| t.hto:1:32: error: syntax error: unexpected `]` |}];
  show "input x : Stream[event, lag --5ms]";
  [%expect {| t.hto:1:30: error: syntax error: unexpected `-` |}];
  show "input a : Num\ninput b : Num extra\ninput c : Num";
  [%expect {| t.hto:2:15: error: syntax error: unexpected `extra` |}]

let%expect_test "a keyword cannot be used as a name" =
  show "input lag : Num";
  [%expect {| t.hto:1:7: error: syntax error: unexpected `lag` |}];
  show "input bar : Num";
  [%expect {| t.hto:1:7: error: syntax error: unexpected `bar` |}]

let%expect_test "a lexer error surfaces through the parser" =
  show "input x : Stream[event, lag 1.5s]";
  [%expect {| t.hto:1:29: error: a duration must be a whole number of its unit; write 1500ms, not 1.5s |}];
  show "input x : Num @";
  [%expect {| t.hto:1:15: error: unexpected character `@` |}];
  show "input x : Stream[bar 5sec, lag 0s]";
  [%expect {| t.hto:1:22: error: unknown duration unit `sec`; expected ns, us, ms, s or min |}]

let%expect_test "the first syntax error wins over a later lexer error" =
  show "input x Num @";
  [%expect {| t.hto:1:9: error: syntax error: unexpected `Num` |}]

let%expect_test "panel and universe types" =
  show
    "input p : Panel[event, lag 0ms]\ninput q : Panel[bar 1min, lag -5ms]\n\
     input u : Universe[bar 1min, lag 0ms]\nlet v : Universe[bar 1s, lag +2s] = u\n\
     let w : Panel[event, lag 1s] = p";
  [%expect {|
    input p : Panel[event, lag 0s]
      decl 1:1-1:32
      name 1:7-1:8
      type 1:11-1:32
    input q : Panel[bar 1min, lag -5ms]
      decl 2:1-2:36
      name 2:7-2:8
      type 2:11-2:36
    input u : Universe[bar 1min, lag 0s]
      decl 3:1-3:38
      name 3:7-3:8
      type 3:11-3:38
    let v : Universe[bar 1s, lag 2s] = u
      decl 4:1-4:38
      name 4:5-4:6
      type 4:9-4:34
      expr 4:37-4:38 var u
    let w : Panel[event, lag 1s] = p
      decl 5:1-5:33
      name 5:5-5:6
      type 5:9-5:29
      expr 5:32-5:33 var p
    |}];
  show "input p : Panel[event]";
  [%expect {| t.hto:1:22: error: syntax error: unexpected `]` |}];
  show "input u : Universe";
  [%expect {| t.hto:1:19: error: syntax error: unexpected end of file |}];
  show "input Panel : Num";
  [%expect {| t.hto:1:7: error: syntax error: unexpected `Panel` |}];
  show "let x = Universe";
  [%expect {| t.hto:1:9: error: syntax error: unexpected `Universe` |}]
