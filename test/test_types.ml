(* Expect tests for the lag arithmetic in Types. *)

open Hitherto

let samples : Types.lag list =
  [ Finite Int64.min_int; Finite (-5L); Finite (-1L); Finite 0L; Finite 1L; Finite 5L;
    Finite Int64.max_int; Future ]

let deltas : int64 list = [ Int64.neg Int64.max_int; -5L; -1L; 0L; 1L; 5L; Int64.max_int ]

let show = Types.lag_to_signed_string

(* Check a law on every combination of samples and report the count. *)
let law name (holds : unit -> bool list) =
  let results = holds () in
  let failed = List.length (List.filter not results) in
  Printf.printf "%-52s %4d cases, %d failed\n" name (List.length results) failed

let pairs f = List.concat_map (fun a -> List.map (fun b -> f a b) samples) samples

let triples f =
  List.concat_map (fun a -> List.concat_map (fun b -> List.map (fun c -> f a b c) samples) samples)
    samples

let with_delta f = List.concat_map (fun d -> pairs (fun a b -> f a b d)) deltas

let%expect_test "later lags are larger, and Future is the largest" =
  List.iter
    (fun (a, b) ->
      Printf.printf "%-8s <= %-8s %b\n" (show a) (show b) (Types.lag_le a b))
    [ (Finite (-5L), Finite 0L); (Finite 0L, Finite 0L); (Finite 5L, Finite 0L);
      (Finite Int64.max_int, Future); (Future, Finite Int64.max_int); (Future, Future) ];
  [%expect {|
    -5ns     <= 0s       true
    0s       <= 0s       true
    +5ns     <= 0s       false
    +9223372036854775807ns <= `future` true
    `future` <= +9223372036854775807ns false
    `future` <= `future` true
    |}]

let%expect_test "a feature is safe at zero or below" =
  List.iter
    (fun l -> Printf.printf "%-8s %b\n" (show l) (Types.lag_is_safe l))
    [ Finite (-1L); Finite 0L; Finite 1L; Future ];
  [%expect {|
    -1ns     true
    0s       true
    +1ns     false
    `future` false
    |}]

let%expect_test "combining takes the later lag" =
  List.iter
    (fun (a, b) -> Printf.printf "max %-6s %-6s = %s\n" (show a) (show b) (show (Types.lag_max a b)))
    [ (Finite 0L, Finite 5L); (Finite 5L, Finite 0L); (Finite (-5L), Finite (-1L));
      (Finite 5L, Future); (Future, Finite 5L) ];
  [%expect {|
    max 0s     +5ns   = +5ns
    max +5ns   0s     = +5ns
    max -5ns   -1ns   = -1ns
    max +5ns   `future` = `future`
    max `future` +5ns   = `future`
    |}]

let%expect_test "adding and subtracting a delay" =
  let s = 1_000_000_000L in
  Printf.printf "0s + 5s      = %s\n" (show (Types.lag_add (Finite 0L) (Int64.mul 5L s)));
  Printf.printf "0s - 1s      = %s\n" (show (Types.lag_sub (Finite 0L) s));
  Printf.printf "5ms - 5ms    = %s\n" (show (Types.lag_sub (Finite 5_000_000L) 5_000_000L));
  Printf.printf "-1s + 1500ms = %s\n" (show (Types.lag_add (Finite (Int64.neg s)) 1_500_000_000L));
  Printf.printf "future + 5s  = %s\n" (show (Types.lag_add Future (Int64.mul 5L s)));
  Printf.printf "future - 5s  = %s\n" (show (Types.lag_sub Future (Int64.mul 5L s)));
  [%expect {|
    0s + 5s      = +5s
    0s - 1s      = -1s
    5ms - 5ms    = 0s
    -1s + 1500ms = +500ms
    future + 5s  = `future`
    future - 5s  = `future`
    |}]

let%expect_test "arithmetic saturates and never wraps around" =
  let biggest = Types.Finite Int64.max_int and smallest = Types.Finite Int64.min_int in
  Printf.printf "largest + 1ns   = %s\n" (show (Types.lag_add biggest 1L));
  Printf.printf "largest - (-1)  = %s\n" (show (Types.lag_sub biggest (-1L)));
  Printf.printf "smallest - 1ns  = %s\n" (show (Types.lag_sub smallest 1L));
  Printf.printf "smallest + (-1) = %s\n" (show (Types.lag_add smallest (-1L)));
  Printf.printf "largest - 1ns   = %s\n" (show (Types.lag_sub biggest 1L));
  Printf.printf "smallest + 1ns  = %s\n" (show (Types.lag_add smallest 1L));
  [%expect {|
    largest + 1ns   = `future`
    largest - (-1)  = `future`
    smallest - 1ns  = -9223372036854775808ns
    smallest + (-1) = -9223372036854775808ns
    largest - 1ns   = +9223372036854775806ns
    smallest + 1ns  = -9223372036854775807ns
    |}]

let%expect_test "the laws the checker relies on" =
  law "max is commutative" (fun () ->
      pairs (fun a b -> Types.lag_equal (Types.lag_max a b) (Types.lag_max b a)));
  law "max is associative" (fun () ->
      triples (fun a b c ->
          Types.lag_equal
            (Types.lag_max a (Types.lag_max b c))
            (Types.lag_max (Types.lag_max a b) c)));
  law "max a a = a" (fun () -> List.map (fun a -> Types.lag_equal (Types.lag_max a a) a) samples);
  law "max is an upper bound of both" (fun () ->
      pairs (fun a b ->
          let m = Types.lag_max a b in
          Types.lag_le a m && Types.lag_le b m));
  law "max is one of its arguments" (fun () ->
      pairs (fun a b ->
          let m = Types.lag_max a b in
          Types.lag_equal m a || Types.lag_equal m b));
  law "Future absorbs: max a future = future" (fun () ->
      List.map (fun a -> Types.lag_equal (Types.lag_max a Future) Future) samples);
  law "any two lags are comparable" (fun () ->
      pairs (fun a b -> Types.lag_le a b || Types.lag_le b a));
  law "adding zero changes nothing" (fun () ->
      List.map (fun a -> Types.lag_equal (Types.lag_add a 0L) a && Types.lag_equal (Types.lag_sub a 0L) a)
        samples);
  law "adding keeps order: a <= b gives a+d <= b+d" (fun () ->
      with_delta (fun a b d ->
          (not (Types.lag_le a b)) || Types.lag_le (Types.lag_add a d) (Types.lag_add b d)));
  law "subtracting keeps order: a <= b gives a-d <= b-d" (fun () ->
      with_delta (fun a b d ->
          (not (Types.lag_le a b)) || Types.lag_le (Types.lag_sub a d) (Types.lag_sub b d)));
  law "adding distributes over max" (fun () ->
      with_delta (fun a b d ->
          Types.lag_equal
            (Types.lag_add (Types.lag_max a b) d)
            (Types.lag_max (Types.lag_add a d) (Types.lag_add b d))));
  law "subtracting d is adding -d" (fun () ->
      with_delta (fun a _ d -> Types.lag_equal (Types.lag_sub a d) (Types.lag_add a (Int64.neg d))));
  law "a positive delay never makes a lag earlier" (fun () ->
      with_delta (fun a _ d ->
          Int64.compare d 0L < 0 || Types.lag_le a (Types.lag_add a d)));
  law "a positive shift never makes a lag later" (fun () ->
      with_delta (fun a _ d ->
          Int64.compare d 0L < 0 || Types.lag_le (Types.lag_sub a d) a));
  [%expect {|
    max is commutative                                     64 cases, 0 failed
    max is associative                                    512 cases, 0 failed
    max a a = a                                             8 cases, 0 failed
    max is an upper bound of both                          64 cases, 0 failed
    max is one of its arguments                            64 cases, 0 failed
    Future absorbs: max a future = future                   8 cases, 0 failed
    any two lags are comparable                            64 cases, 0 failed
    adding zero changes nothing                             8 cases, 0 failed
    adding keeps order: a <= b gives a+d <= b+d           448 cases, 0 failed
    subtracting keeps order: a <= b gives a-d <= b-d      448 cases, 0 failed
    adding distributes over max                           448 cases, 0 failed
    subtracting d is adding -d                            448 cases, 0 failed
    a positive delay never makes a lag earlier            448 cases, 0 failed
    a positive shift never makes a lag later              448 cases, 0 failed
    |}]

let%expect_test "printing lags and types" =
  let s = 1_000_000_000L in
  List.iter
    (fun (l : Types.lag) ->
      Printf.printf "%-10s in a type, %-10s in a message\n" (Types.lag_to_string l)
        (Types.lag_to_signed_string l))
    [ Finite 0L; Finite (Int64.mul 5L s); Finite (Int64.neg s); Finite 1_500_000_000L; Future ];
  List.iter
    (fun (t : Types.t) -> Printf.printf "%s, called a %s\n" (Types.to_string t) (Types.kind_name t))
    [ Num; Duration; Stream (Event, Finite 0L); Stream (Bar (Int64.mul 60L s), Finite (-5_000_000L));
      Stream (Event, Future) ];
  [%expect {|
    0s         in a type, 0s         in a message
    5s         in a type, +5s        in a message
    -1s        in a type, -1s        in a message
    1500ms     in a type, +1500ms    in a message
    future     in a type, `future`   in a message
    Num, called a Num
    Duration, called a Duration
    Stream[event, lag 0s], called a stream
    Stream[bar 1min, lag -5ms], called a stream
    Stream[event, lag future], called a stream
    |}]

let%expect_test "grids are equal only when they are the same grid" =
  let s = 1_000_000_000L in
  List.iter
    (fun ((a : Types.grid), (b : Types.grid)) ->
      Printf.printf "%-8s %-8s %b\n" (Types.grid_to_string a) (Types.grid_to_string b)
        (Types.grid_equal a b))
    [ (Event, Event); (Bar s, Bar s); (Bar s, Bar (Int64.mul 60L s)); (Event, Bar s); (Bar s, Event) ];
  [%expect {|
    event    event    true
    bar 1s   bar 1s   true
    bar 1s   bar 1min false
    event    bar 1s   false
    bar 1s   event    false
    |}]
