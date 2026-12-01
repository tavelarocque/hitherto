(* Jane Street Incremental streaming runtime for Hitherto (`--backend ocaml`).
 *
 * Compiles Hitherto's SSA temporal DAG directly onto `Incremental.Make ()`:
 *   - Each input stream is an `event list Incr.Var.t` fed tick-by-tick.
 *   - Each temporal operator (`bar`, `rolling`, `asof`, `shift`, `ewm`,
 *     `zscore`, `minmax`, `fill`, arithmetic, math, conditionals) is an
 *     `Incr.t` node with an empty-batch cutoff so unchanged or quiet
 *     subgraphs are pruned automatically during `Incr.stabilize ()`.
 *   - Only causal (`lag <= 0`) features are admitted by the Hitherto type
 *     checker, so every stabilization step is guaranteed look-ahead free.
 *)

open Core
module Incr = Incremental.Make ()

type event =
  { ts : Int64.t
  ; value : float
  }

let is_nan = Float.is_nan

let empty_batch_cutoff : event list Incr.Cutoff.t =
  Incr.Cutoff.create (fun ~old_value ~new_value ->
    List.is_empty old_value && List.is_empty new_value)
;;

let with_cutoff (node : event list Incr.t) : event list Incr.t =
  Incr.set_cutoff node empty_batch_cutoff;
  node
;;

let ceil_div_mul (ts : Int64.t) (step : Int64.t) : Int64.t =
  let open Int64 in
  let r = rem ts step in
  let r = if r < 0L then r + step else r in
  if r = 0L then ts else ts + (step - r)
;;

let neg (s : event list Incr.t) : event list Incr.t =
  with_cutoff
    (Incr.map s ~f:(fun evs ->
       List.map evs ~f:(fun e -> { e with value = Float.neg e.value })))
;;

let apply_binop (a : float) (b : float) (op : char) : float =
  match op with
  | '+' -> a +. b
  | '-' -> a -. b
  | '*' -> a *. b
  | '/' -> a /. b
  | _ -> Float.nan
;;

let binop_scalar (s : event list Incr.t) (c : float) (op : char) (scalar_left : bool)
  : event list Incr.t
  =
  with_cutoff
    (Incr.map s ~f:(fun evs ->
       List.map evs ~f:(fun e ->
         let v =
           if scalar_left then apply_binop c e.value op else apply_binop e.value c op
         in
         { e with value = v })))
;;

let binop
      ~(flush : bool Incr.t)
      (a : event list Incr.t)
      (b : event list Incr.t)
      (op : char)
  : event list Incr.t
  =
  let qa : event Queue.t = Queue.create () in
  let qb : event Queue.t = Queue.create () in
  let max_a = ref Int64.min_value in
  let max_b = ref Int64.min_value in
  with_cutoff
    (Incr.map3 a b flush ~f:(fun ea eb fl ->
       List.iter ea ~f:(fun e ->
         if Int64.(e.ts > !max_a) then max_a := e.ts;
         Queue.enqueue qa e);
       List.iter eb ~f:(fun e ->
         if Int64.(e.ts > !max_b) then max_b := e.ts;
         Queue.enqueue qb e);
       let out = ref [] in
       let stop = ref false in
       while not !stop do
         match Queue.peek qa, Queue.peek qb with
         | Some x, Some y ->
           let c = Int64.compare x.ts y.ts in
           if c = 0
           then (
             ignore (Queue.dequeue_exn qa);
             ignore (Queue.dequeue_exn qb);
             out := { ts = x.ts; value = apply_binop x.value y.value op } :: !out)
           else if c < 0
           then (
             ignore (Queue.dequeue_exn qa);
             out := { ts = x.ts; value = Float.nan } :: !out)
           else (
             ignore (Queue.dequeue_exn qb);
             out := { ts = y.ts; value = Float.nan } :: !out)
         | Some x, None when fl || Int64.(x.ts < !max_b) ->
           ignore (Queue.dequeue_exn qa);
           out := { ts = x.ts; value = Float.nan } :: !out
         | None, Some y when fl || Int64.(y.ts < !max_a) ->
           ignore (Queue.dequeue_exn qb);
           out := { ts = y.ts; value = Float.nan } :: !out
         | _ -> stop := true
       done;
       List.rev !out))
;;

let shift (s : event list Incr.t) (by_ns : Int64.t) : event list Incr.t =
  with_cutoff
    (Incr.map s ~f:(fun evs ->
       List.map evs ~f:(fun e -> { e with ts = Int64.(e.ts + by_ns) })))
;;

let fill_scalar (s : event list Incr.t) (c : float) : event list Incr.t =
  with_cutoff
    (Incr.map s ~f:(fun evs ->
       List.map evs ~f:(fun e ->
         if is_nan e.value then { e with value = c } else e)))
;;

let fill_stream
      ~(flush : bool Incr.t)
      (s : event list Incr.t)
      (b : event list Incr.t)
  : event list Incr.t
  =
  let qs : event Queue.t = Queue.create () in
  let qb : event Queue.t = Queue.create () in
  let max_b = ref Int64.min_value in
  with_cutoff
    (Incr.map3 s b flush ~f:(fun es eb fl ->
       List.iter es ~f:(Queue.enqueue qs);
       List.iter eb ~f:(fun e ->
         if Int64.(e.ts > !max_b) then max_b := e.ts;
         Queue.enqueue qb e);
       let out = ref [] in
       let stop = ref false in
       while not !stop do
         match Queue.peek qs with
         | None -> stop := true
         | Some x ->
           if not (is_nan x.value)
           then (
             ignore (Queue.dequeue_exn qs);
             out := x :: !out)
           else (
             while
               match Queue.peek qb with
               | Some y -> Int64.(y.ts < x.ts)
               | None -> false
             do
               ignore (Queue.dequeue_exn qb)
             done;
             match Queue.peek qb with
             | Some y when Int64.(y.ts = x.ts) ->
               ignore (Queue.dequeue_exn qs);
               out := { x with value = y.value } :: !out
             | Some _ ->
               ignore (Queue.dequeue_exn qs);
               out := { x with value = Float.nan } :: !out
             | None when fl || Int64.(x.ts <= !max_b) ->
               ignore (Queue.dequeue_exn qs);
               out := { x with value = Float.nan } :: !out
             | None -> stop := true)
       done;
       List.rev !out))
;;

let asof (clock : event list Incr.t) (b : event list Incr.t) : event list Incr.t =
  let qb : event Queue.t = Queue.create () in
  let has_last = ref false in
  let last_val = ref Float.nan in
  with_cutoff
    (Incr.map2 clock b ~f:(fun ec eb ->
       List.iter eb ~f:(Queue.enqueue qb);
       List.map ec ~f:(fun c ->
         while
           match Queue.peek qb with
           | Some y -> Int64.(y.ts <= c.ts)
           | None -> false
         do
           let y = Queue.dequeue_exn qb in
           last_val := y.value;
           has_last := true
         done;
         { ts = c.ts; value = (if !has_last then !last_val else Float.nan) })))
;;

let bar
      ~(flush : bool Incr.t)
      (s : event list Incr.t)
      (width_ns : Int64.t)
      (how : string)
      (stamp : string)
  : event list Incr.t
  =
  let offset = if String.equal stamp "at_start" then Int64.neg width_ns else 0L in
  let empty_val = if String.equal how "count" then 0.0 else Float.nan in
  let cur_end = ref None in
  let n = ref 0 in
  let ksum = ref 0.0 in
  let kc = ref 0.0 in
  let wmean = ref 0.0 in
  let wm2 = ref 0.0 in
  let lo = ref Float.infinity in
  let hi = ref Float.neg_infinity in
  let first = ref Float.nan in
  let last = ref Float.nan in
  let reset_bar () =
    n := 0;
    ksum := 0.0;
    kc := 0.0;
    wmean := 0.0;
    wm2 := 0.0;
    lo := Float.infinity;
    hi := Float.neg_infinity;
    first := Float.nan;
    last := Float.nan
  in
  let finalize_bar () =
    let cnt = !n in
    match how with
    | "count" -> Float.of_int cnt
    | "sum" -> if cnt = 0 then Float.nan else !ksum
    | "mean" ->
      if cnt = 0
      then Float.nan
      else if Float.( = ) !lo !hi
      then !lo
      else !ksum /. Float.of_int cnt
    | "std" ->
      if cnt < 2
      then Float.nan
      else if Float.( = ) !lo !hi
      then 0.0
      else Float.sqrt (Float.max 0.0 (!wm2 /. Float.of_int (cnt - 1)))
    | "min" -> if cnt = 0 then Float.nan else !lo
    | "max" -> if cnt = 0 then Float.nan else !hi
    | "first" -> !first
    | "last" -> !last
    | _ -> Float.nan
  in
  let add_val v =
    if not (is_nan v)
    then
      if !n = 0
      then (
        n := 1;
        ksum := v;
        kc := 0.0;
        wmean := v;
        wm2 := 0.0;
        lo := v;
        hi := v;
        first := v;
        last := v)
      else (
        incr n;
        let y = v -. !kc in
        let t = !ksum +. y in
        let c = t -. !ksum -. y in
        kc := if is_nan c then 0.0 else c;
        ksum := t;
        let before = !wmean in
        let after = before +. ((v -. before) /. Float.of_int !n) in
        wm2 := !wm2 +. ((v -. after) *. (v -. before));
        wmean := after;
        if Float.(v < !lo) then lo := v;
        if Float.(v > !hi) then hi := v;
        last := v)
  in
  with_cutoff
    (Incr.map2 s flush ~f:(fun evs fl ->
       let out = ref [] in
       List.iter evs ~f:(fun e ->
         let b_end = ceil_div_mul e.ts width_ns in
         match !cur_end with
         | None ->
           cur_end := Some b_end;
           reset_bar ();
           add_val e.value
         | Some ce when Int64.(b_end = ce) -> add_val e.value
         | Some ce ->
           out := { ts = Int64.(ce + offset); value = finalize_bar () } :: !out;
           let next_b = ref Int64.(ce + width_ns) in
           while Int64.(!next_b < b_end) do
             out := { ts = Int64.(!next_b + offset); value = empty_val } :: !out;
             next_b := Int64.(!next_b + width_ns)
           done;
           cur_end := Some b_end;
           reset_bar ();
           add_val e.value);
       (match fl, !cur_end with
        | true, Some ce ->
          out := { ts = Int64.(ce + offset); value = finalize_bar () } :: !out;
          cur_end := None;
          reset_bar ()
        | _ -> ());
       List.rev !out))
;;

let rolling
      (s : event list Incr.t)
      (width_ns : Int64.t)
      (how : string)
      (min_count : int option)
  : event list Incr.t
  =
  let win : event Queue.t = Queue.create () in
  let n_valid = ref 0 in
  let running_sum = ref 0.0 in
  let steps = ref 0 in
  let check_mc cnt =
    match min_count with
    | Some mc -> cnt < mc
    | None -> false
  in
  with_cutoff
    (Incr.map s ~f:(fun evs ->
       List.map evs ~f:(fun e ->
         Queue.enqueue win e;
         if not (is_nan e.value)
         then (
           incr n_valid;
           running_sum := !running_sum +. e.value);
         let cutoff = Int64.(e.ts - width_ns) in
         let evicted = ref false in
         while
           match Queue.peek win with
           | Some front -> Int64.(front.ts <= cutoff)
           | None -> false
         do
           let old = Queue.dequeue_exn win in
           if not (is_nan old.value)
           then (
             decr n_valid;
             running_sum := !running_sum -. old.value;
             evicted := true)
         done;
         if !evicted && String.equal how "sum"
         then (
           incr steps;
           if !steps >= Int.max !n_valid 256 * 8
           then (
             let exact = ref 0.0 in
             Queue.iter win ~f:(fun x ->
               if not (is_nan x.value) then exact := !exact +. x.value);
             running_sum := !exact;
             steps := 0));
         let cnt = !n_valid in
         let res =
           if String.equal how "count"
           then if check_mc cnt then Float.nan else Float.of_int cnt
           else if cnt = 0 || check_mc cnt
           then Float.nan
           else (
             match how with
             | "sum" -> !running_sum
             | "mean" ->
               let lo = ref Float.infinity in
               let hi = ref Float.neg_infinity in
               let acc = ref 0.0 in
               Queue.iter win ~f:(fun x ->
                 if not (is_nan x.value)
                 then (
                   acc := !acc +. x.value;
                   if Float.(x.value < !lo) then lo := x.value;
                   if Float.(x.value > !hi) then hi := x.value));
               if Float.( = ) !lo !hi then !lo else !acc /. Float.of_int cnt
             | "std" ->
               if cnt < 2
               then Float.nan
               else (
                 let lo = ref Float.infinity in
                 let hi = ref Float.neg_infinity in
                 let acc = ref 0.0 in
                 Queue.iter win ~f:(fun x ->
                   if not (is_nan x.value)
                   then (
                     acc := !acc +. x.value;
                     if Float.(x.value < !lo) then lo := x.value;
                     if Float.(x.value > !hi) then hi := x.value));
                 if Float.( = ) !lo !hi
                 then 0.0
                 else (
                   let mean = !acc /. Float.of_int cnt in
                   let ss = ref 0.0 in
                   Queue.iter win ~f:(fun x ->
                     if not (is_nan x.value)
                     then (
                       let d = x.value -. mean in
                       ss := !ss +. (d *. d)));
                   Float.sqrt (Float.max 0.0 (!ss /. Float.of_int (cnt - 1)))))
             | "min" ->
               let lo = ref Float.infinity in
               Queue.iter win ~f:(fun x ->
                 if (not (is_nan x.value)) && Float.(x.value < !lo) then lo := x.value);
               !lo
             | "max" ->
               let hi = ref Float.neg_infinity in
               Queue.iter win ~f:(fun x ->
                 if (not (is_nan x.value)) && Float.(x.value > !hi) then hi := x.value);
               !hi
             | "first" ->
               let found = ref Float.nan in
               let got = ref false in
               Queue.iter win ~f:(fun x ->
                 if (not !got) && not (is_nan x.value)
                 then (
                   found := x.value;
                   got := true));
               !found
             | "last" ->
               let found = ref Float.nan in
               Queue.iter win ~f:(fun x ->
                 if not (is_nan x.value) then found := x.value);
               !found
             | _ -> Float.nan)
         in
         { ts = e.ts; value = res })))
;;

let ewm (s : event list Incr.t) (halflife_ns : Int64.t) (how : string)
  : event list Incr.t
  =
  let ln2_over_h = Float.log 2.0 /. Float.of_int64 halflife_ns in
  let count = ref 0 in
  let w = ref 0.0 in
  let w2 = ref 0.0 in
  let mean = ref 0.0 in
  let m2 = ref 0.0 in
  let lo = ref 0.0 in
  let hi = ref 0.0 in
  let last_t = ref 0L in
  with_cutoff
    (Incr.map s ~f:(fun evs ->
       List.map evs ~f:(fun e ->
         let t = e.ts in
         let v = e.value in
         if !count > 0 && Int64.(t > !last_t)
         then (
           let d = Float.exp (Float.neg ln2_over_h *. Float.of_int64 Int64.(t - !last_t)) in
           w := !w *. d;
           w2 := !w2 *. d *. d;
           m2 := !m2 *. d;
           last_t := t);
         if not (is_nan v)
         then
           if !count = 0
           then (
             count := 1;
             w := 1.0;
             w2 := 1.0;
             mean := v;
             m2 := 0.0;
             lo := v;
             hi := v;
             last_t := t)
           else (
             incr count;
             let w_prev = !w in
             w := w_prev +. 1.0;
             w2 := !w2 +. 1.0;
             let delta = v -. !mean in
             mean := !mean +. (delta /. !w);
             m2 := !m2 +. (w_prev /. !w *. delta *. delta);
             if Float.(v < !lo) then lo := v;
             if Float.(v > !hi) then hi := v);
         let out_v =
           if !count = 0
           then Float.nan
           else if String.equal how "mean"
           then if Float.( = ) !lo !hi then !lo else !mean
           else if !count >= 2
           then
             if Float.( = ) !lo !hi
             then 0.0
             else (
               let denom = !w -. (!w2 /. !w) in
               if Float.(denom > 0.0)
               then Float.sqrt (Float.max 0.0 (!m2 /. denom))
               else Float.nan)
           else Float.nan
         in
         { ts = t; value = out_v })))
;;

let zscore_expanding (s : event list Incr.t) : event list Incr.t =
  let n = ref 0 in
  let mean = ref 0.0 in
  let m2 = ref 0.0 in
  let lo = ref Float.infinity in
  let hi = ref Float.neg_infinity in
  with_cutoff
    (Incr.map s ~f:(fun evs ->
       List.map evs ~f:(fun e ->
         let v = e.value in
         if is_nan v
         then e
         else (
           incr n;
           let before = !mean in
           mean := before +. ((v -. before) /. Float.of_int !n);
           m2 := !m2 +. ((v -. !mean) *. (v -. before));
           if Float.(v < !lo) then lo := v;
           if Float.(v > !hi) then hi := v;
           let res =
             if !n >= 2 && Float.( <> ) !lo !hi
             then (
               let sd = Float.sqrt (Float.max 0.0 (!m2 /. Float.of_int (!n - 1))) in
               if Float.(sd > 0.0) then (v -. !mean) /. sd else Float.nan)
             else Float.nan
           in
           { ts = e.ts; value = res }))))
;;

let minmax_expanding (s : event list Incr.t) : event list Incr.t =
  let lo = ref Float.infinity in
  let hi = ref Float.neg_infinity in
  with_cutoff
    (Incr.map s ~f:(fun evs ->
       List.map evs ~f:(fun e ->
         let v = e.value in
         if is_nan v
         then e
         else (
           if Float.(v < !lo) then lo := v;
           if Float.(v > !hi) then hi := v;
           let res =
             if Float.( <> ) !lo !hi then (v -. !lo) /. (!hi -. !lo) else Float.nan
           in
           { ts = e.ts; value = res }))))
;;

let unary_math_scalar (v : float) (op : string) : float =
  if is_nan v
  then Float.nan
  else (
    match op with
    | "abs" -> Float.abs v
    | "log" -> if Float.(v > 0.0) then Float.log v else Float.nan
    | "exp" -> Float.exp v
    | "sqrt" -> if Float.(v >= 0.0) then Float.sqrt v else Float.nan
    | "sign" ->
      if Float.(v > 0.0) then 1.0 else if Float.(v < 0.0) then -1.0 else 0.0
    | _ -> Float.nan)
;;

let unary_math (s : event list Incr.t) (op : string) : event list Incr.t =
  with_cutoff
    (Incr.map s ~f:(fun evs ->
       List.map evs ~f:(fun e -> { e with value = unary_math_scalar e.value op })))
;;

let clip_scalar (s : event list Incr.t) (lo : float) (hi : float) : event list Incr.t =
  with_cutoff
    (Incr.map s ~f:(fun evs ->
       List.map evs ~f:(fun e ->
         let v = e.value in
         let r =
           if is_nan v || is_nan lo || is_nan hi
           then Float.nan
           else Float.min hi (Float.max lo v)
         in
         { e with value = r })))
;;

let cmp_scalar (a : float) (b : float) (op : string) : float =
  if is_nan a || is_nan b
  then Float.nan
  else (
    let ok =
      match op with
      | "gt" -> Float.(a > b)
      | "ge" -> Float.(a >= b)
      | "lt" -> Float.(a < b)
      | "le" -> Float.(a <= b)
      | "eq" -> Float.( = ) a b
      | "ne" -> Float.( <> ) a b
      | _ -> false
    in
    if ok then 1.0 else 0.0)
;;

let cmp_stream_scalar
      (s : event list Incr.t)
      (c : float)
      (op : string)
      (scalar_left : bool)
  : event list Incr.t
  =
  with_cutoff
    (Incr.map s ~f:(fun evs ->
       List.map evs ~f:(fun e ->
         let r =
           if scalar_left then cmp_scalar c e.value op else cmp_scalar e.value c op
         in
         { e with value = r })))
;;

let where_scalar (cond : event list Incr.t) (a : float) (b : float) : event list Incr.t =
  with_cutoff
    (Incr.map cond ~f:(fun evs ->
       List.map evs ~f:(fun e ->
         let r =
           if is_nan e.value
           then Float.nan
           else if Float.( <> ) e.value 0.0
           then a
           else b
         in
         { e with value = r })))
;;
