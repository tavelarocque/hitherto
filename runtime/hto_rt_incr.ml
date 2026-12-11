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
 *
 * Every operator is written once as a step function (`*_step`): state in
 * closures, a batch of rows in, a batch of rows out. A stream operator is
 * that step inside one `Incr.t` node. A panel operator keeps one step per
 * symbol, created when the symbol's first row arrives, inside one `Incr.t`
 * node per panel (see "Panels and universes" at the end of this file).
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

let neg_step : event list -> event list =
  fun evs ->
       List.map evs ~f:(fun e -> { e with value = Float.neg e.value })
;;

let neg (s : event list Incr.t) : event list Incr.t =
  with_cutoff (Incr.map s ~f:(neg_step))
;;

let apply_binop (a : float) (b : float) (op : char) : float =
  match op with
  | '+' -> a +. b
  | '-' -> a -. b
  | '*' -> a *. b
  | '/' -> a /. b
  | _ -> Float.nan
;;

let binop_scalar_step (c : float) (op : char) (scalar_left : bool) : event list -> event list =
  fun evs ->
       List.map evs ~f:(fun e ->
         let v =
           if scalar_left then apply_binop c e.value op else apply_binop e.value c op
         in
         { e with value = v })
;;

let binop_scalar (s : event list Incr.t) (c : float) (op : char) (scalar_left : bool)
  : event list Incr.t
  =
  with_cutoff (Incr.map s ~f:(binop_scalar_step c op scalar_left))
;;

let binop_step (op : char) : event list -> event list -> bool -> event list =
  let qa : event Queue.t = Queue.create () in
  let qb : event Queue.t = Queue.create () in
  let max_a = ref Int64.min_value in
  let max_b = ref Int64.min_value in
  fun ea eb fl ->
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
       List.rev !out
;;

let binop
      ~(flush : bool Incr.t)
      (a : event list Incr.t)
      (b : event list Incr.t)
      (op : char)
  : event list Incr.t
  =
  with_cutoff (Incr.map3 a b flush ~f:(binop_step op))
;;

let shift_step (by_ns : Int64.t) : event list -> event list =
  fun evs ->
       List.map evs ~f:(fun e -> { e with ts = Int64.(e.ts + by_ns) })
;;

let shift (s : event list Incr.t) (by_ns : Int64.t) : event list Incr.t =
  with_cutoff (Incr.map s ~f:(shift_step by_ns))
;;

let fill_scalar_step (c : float) : event list -> event list =
  fun evs ->
       List.map evs ~f:(fun e ->
         if is_nan e.value then { e with value = c } else e)
;;

let fill_scalar (s : event list Incr.t) (c : float) : event list Incr.t =
  with_cutoff (Incr.map s ~f:(fill_scalar_step c))
;;

let fill_stream_step () : event list -> event list -> bool -> event list =
  let qs : event Queue.t = Queue.create () in
  let qb : event Queue.t = Queue.create () in
  let max_b = ref Int64.min_value in
  fun es eb fl ->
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
       List.rev !out
;;

let fill_stream
      ~(flush : bool Incr.t)
      (s : event list Incr.t)
      (b : event list Incr.t)
  : event list Incr.t
  =
  with_cutoff (Incr.map3 s b flush ~f:(fill_stream_step ()))
;;

let asof_step () : event list -> event list -> event list =
  let qb : event Queue.t = Queue.create () in
  let has_last = ref false in
  let last_val = ref Float.nan in
  fun ec eb ->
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
         { ts = c.ts; value = (if !has_last then !last_val else Float.nan) })
;;

let asof (clock : event list Incr.t) (b : event list Incr.t) : event list Incr.t =
  with_cutoff (Incr.map2 clock b ~f:(asof_step ()))
;;

let bar_step ?end_ns (width_ns : Int64.t) (how : string) (stamp : string) : event list -> bool -> event list =
  let offset = if String.equal stamp "at_start" then Int64.neg width_ns else 0L in
  let empty_val = if String.equal how "count" then 0.0 else Float.nan in
  let cur_end = ref None in
  let last_end = ref None in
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
  fun evs fl ->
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
       (match !out with
        | x :: _ -> last_end := Some Int64.(x.ts - offset)
        | [] -> ());
       (* A panel's bars run on to the bar that holds the end of the sample,
          as in the batch runtime: having a bar must not say the symbol has a
          later row. `end_ns` reads the latest timestamp pushed so far. *)
       (match fl, end_ns, !last_end with
        | true, Some get_end, Some le ->
          let e = get_end () in
          if Int64.(e > min_value)
          then (
            let final_end = ceil_div_mul e width_ns in
            let b = ref Int64.(le + width_ns) in
            while Int64.(!b <= final_end) do
              out := { ts = Int64.(!b + offset); value = empty_val } :: !out;
              last_end := Some !b;
              b := Int64.(!b + width_ns)
            done)
        | _ -> ());
       List.rev !out
;;

let bar
      ~(flush : bool Incr.t)
      (s : event list Incr.t)
      (width_ns : Int64.t)
      (how : string)
      (stamp : string)
  : event list Incr.t
  =
  with_cutoff (Incr.map2 s flush ~f:(bar_step width_ns how stamp))
;;

let rolling_step (width_ns : Int64.t) (how : string) (min_count : int option) : event list -> event list =
  let win : event Queue.t = Queue.create () in
  let n_valid = ref 0 in
  let running_sum = ref 0.0 in
  let steps = ref 0 in
  let check_mc cnt =
    match min_count with
    | Some mc -> cnt < mc
    | None -> false
  in
  fun evs ->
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
         { ts = e.ts; value = res })
;;

let rolling
      (s : event list Incr.t)
      (width_ns : Int64.t)
      (how : string)
      (min_count : int option)
  : event list Incr.t
  =
  with_cutoff (Incr.map s ~f:(rolling_step width_ns how min_count))
;;

let paired_value
      (win : (Int64.t * float * float) Queue.t)
      (how : string)
      (least : int)
  : float
  =
  let n = ref 0 in
  let has_inf = ref false in
  let x0 = ref 0.0 in
  let y0 = ref 0.0 in
  let lo_x = ref Float.infinity in
  let hi_x = ref Float.neg_infinity in
  let lo_y = ref Float.infinity in
  let hi_y = ref Float.neg_infinity in
  let sx = ref 0.0 in
  let cx = ref 0.0 in
  let sy = ref 0.0 in
  let cy = ref 0.0 in
  let add_comp s c v =
    let t = !s +. v in
    if Float.(abs !s >= abs v)
    then c := !c +. (!s -. t +. v)
    else c := !c +. (v -. t +. !s);
    s := t
  in
  Queue.iter win ~f:(fun (_, x, y) ->
    if Float.is_inf x || Float.is_inf y
    then has_inf := true
    else (
      if !n = 0
      then (
        x0 := x;
        y0 := y);
      incr n;
      if Float.(x < !lo_x) then lo_x := x;
      if Float.(x > !hi_x) then hi_x := x;
      if Float.(y < !lo_y) then lo_y := y;
      if Float.(y > !hi_y) then hi_y := y;
      add_comp sx cx (x -. !x0);
      add_comp sy cy (y -. !y0)));
  let cnt = !n in
  if !has_inf || cnt < least
  then Float.nan
  else (
    let flat_x = Float.( = ) !lo_x !hi_x in
    let flat_y = Float.( = ) !lo_y !hi_y in
    if flat_x || flat_y
    then (
      match how with
      | "cov" -> 0.0
      | "beta" -> if flat_y then Float.nan else 0.0
      | _ -> Float.nan)
    else (
      let fn = Float.of_int cnt in
      let mx = (!sx +. !cx) /. fn in
      let my = (!sy +. !cy) /. fn in
      let sxy = ref 0.0 in
      let cxy_c = ref 0.0 in
      let sxx = ref 0.0 in
      let cxx_c = ref 0.0 in
      let syy = ref 0.0 in
      let cyy_c = ref 0.0 in
      Queue.iter win ~f:(fun (_, x, y) ->
        let dx = x -. !x0 -. mx in
        let dy = y -. !y0 -. my in
        add_comp sxy cxy_c (dx *. dy);
        add_comp sxx cxx_c (dx *. dx);
        add_comp syy cyy_c (dy *. dy));
      let cxy = !sxy +. !cxy_c in
      let cxx = !sxx +. !cxx_c in
      let cyy = !syy +. !cyy_c in
      match how with
      | "cov" -> cxy /. Float.of_int (cnt - 1)
      | "beta" -> if Float.(cyy > 0.0) then cxy /. cyy else Float.nan
      | "corr" ->
        if Float.(cxx > 0.0 && cyy > 0.0)
        then
          if cnt = 2
          then if Float.(cxy > 0.0) then 1.0 else if Float.(cxy < 0.0) then -1.0 else 0.0
          else Float.min 1.0 (Float.max (-1.0) (cxy /. Float.sqrt (cxx *. cyy)))
        else Float.nan
      | _ -> Float.nan))
;;

let paired_step (width_ns : Int64.t) (how : string) (min_count : int option)
  : event list -> event list -> bool -> event list
  =
  let least =
    match min_count with
    | Some mc -> Int.max 2 mc
    | None -> 2
  in
  let qa : event Queue.t = Queue.create () in
  let qb : event Queue.t = Queue.create () in
  let max_a = ref Int64.min_value in
  let max_b = ref Int64.min_value in
  let win : (Int64.t * float * float) Queue.t = Queue.create () in
  let push_aligned out ts x y =
    if not (is_nan x || is_nan y) then Queue.enqueue win (ts, x, y);
    let cutoff = Int64.(ts - width_ns) in
    while
      match Queue.peek win with
      | Some (front_ts, _, _) -> Int64.(front_ts <= cutoff)
      | None -> false
    do
      ignore (Queue.dequeue_exn win)
    done;
    out := { ts; value = paired_value win how least } :: !out
  in
  fun ea eb fl ->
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
             push_aligned out x.ts x.value y.value)
           else if c < 0
           then (
             ignore (Queue.dequeue_exn qa);
             push_aligned out x.ts x.value Float.nan)
           else (
             ignore (Queue.dequeue_exn qb);
             push_aligned out y.ts Float.nan y.value)
         | Some x, None when fl || Int64.(x.ts < !max_b) ->
           ignore (Queue.dequeue_exn qa);
           push_aligned out x.ts x.value Float.nan
         | None, Some y when fl || Int64.(y.ts < !max_a) ->
           ignore (Queue.dequeue_exn qb);
           push_aligned out y.ts Float.nan y.value
         | _ -> stop := true
       done;
       List.rev !out
;;

let paired
      ~(flush : bool Incr.t)
      (a : event list Incr.t)
      (b : event list Incr.t)
      (width_ns : Int64.t)
      (how : string)
      (min_count : int option)
  : event list Incr.t
  =
  with_cutoff (Incr.map3 a b flush ~f:(paired_step width_ns how min_count))
;;

let ewm_step (halflife_ns : Int64.t) (how : string) : event list -> event list =
  let ln2_over_h = Float.log 2.0 /. Float.of_int64 halflife_ns in
  let count = ref 0 in
  let w = ref 0.0 in
  let w2 = ref 0.0 in
  let mean = ref 0.0 in
  let m2 = ref 0.0 in
  let lo = ref 0.0 in
  let hi = ref 0.0 in
  let last_t = ref 0L in
  fun evs ->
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
         { ts = t; value = out_v })
;;

let ewm (s : event list Incr.t) (halflife_ns : Int64.t) (how : string)
  : event list Incr.t
  =
  with_cutoff (Incr.map s ~f:(ewm_step halflife_ns how))
;;

let zscore_expanding_step () : event list -> event list =
  let n = ref 0 in
  let mean = ref 0.0 in
  let m2 = ref 0.0 in
  let lo = ref Float.infinity in
  let hi = ref Float.neg_infinity in
  fun evs ->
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
           { ts = e.ts; value = res }))
;;

let zscore_expanding (s : event list Incr.t) : event list Incr.t =
  with_cutoff (Incr.map s ~f:(zscore_expanding_step ()))
;;

let minmax_expanding_step () : event list -> event list =
  let lo = ref Float.infinity in
  let hi = ref Float.neg_infinity in
  fun evs ->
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
           { ts = e.ts; value = res }))
;;

let minmax_expanding (s : event list Incr.t) : event list Incr.t =
  with_cutoff (Incr.map s ~f:(minmax_expanding_step ()))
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

let unary_math_step (op : string) : event list -> event list =
  fun evs ->
       List.map evs ~f:(fun e -> { e with value = unary_math_scalar e.value op })
;;

let unary_math (s : event list Incr.t) (op : string) : event list Incr.t =
  with_cutoff (Incr.map s ~f:(unary_math_step op))
;;

let clip_scalar_step (lo : float) (hi : float) : event list -> event list =
  fun evs ->
       List.map evs ~f:(fun e ->
         let v = e.value in
         let r =
           if is_nan v || is_nan lo || is_nan hi
           then Float.nan
           else Float.min hi (Float.max lo v)
         in
         { e with value = r })
;;

let clip_scalar (s : event list Incr.t) (lo : float) (hi : float) : event list Incr.t =
  with_cutoff (Incr.map s ~f:(clip_scalar_step lo hi))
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

let cmp_stream_scalar_step (c : float) (op : string) (scalar_left : bool) : event list -> event list =
  fun evs ->
       List.map evs ~f:(fun e ->
         let r =
           if scalar_left then cmp_scalar c e.value op else cmp_scalar e.value c op
         in
         { e with value = r })
;;

let cmp_stream_scalar
      (s : event list Incr.t)
      (c : float)
      (op : string)
      (scalar_left : bool)
  : event list Incr.t
  =
  with_cutoff (Incr.map s ~f:(cmp_stream_scalar_step c op scalar_left))
;;

let where_scalar_step (a : float) (b : float) : event list -> event list =
  fun evs ->
       List.map evs ~f:(fun e ->
         let r =
           if is_nan e.value
           then Float.nan
           else if Float.( <> ) e.value 0.0
           then a
           else b
         in
         { e with value = r })
;;

let where_scalar (cond : event list Incr.t) (a : float) (b : float) : event list Incr.t =
  with_cutoff (Incr.map cond ~f:(where_scalar_step a b))
;;

let bar_until
      ~(flush : bool Incr.t)
      ~(end_ns : unit -> Int64.t)
      (s : event list Incr.t)
      (width_ns : Int64.t)
      (how : string)
      (stamp : string)
  : event list Incr.t
  =
  with_cutoff (Incr.map2 s flush ~f:(bar_step ~end_ns width_ns how stamp))
;;

(* ---------------------------------------------------------------------- *)
(* Panels and universes                                                    *)
(*                                                                         *)
(* A panel batch is the rows one stabilization produced, each tagged with  *)
(* its symbol, in order. A universe batch is (symbol, bar) memberships.    *)
(* These follow `runtime/hto_rt_stream.py` operator for operator: per-     *)
(* symbol steps run online, and `top` and `across` hold their bars until   *)
(* `flush`, as the Python streaming engine does when it is replayed.       *)
(* ---------------------------------------------------------------------- *)

type panel = (string * event) list
type universe = (string * Int64.t) list

let empty_panel_cutoff : panel Incr.Cutoff.t =
  Incr.Cutoff.create (fun ~old_value ~new_value ->
    List.is_empty old_value && List.is_empty new_value)
;;

let with_panel_cutoff (node : panel Incr.t) : panel Incr.t =
  Incr.set_cutoff node empty_panel_cutoff;
  node
;;

let empty_universe_cutoff : universe Incr.Cutoff.t =
  Incr.Cutoff.create (fun ~old_value ~new_value ->
    List.is_empty old_value && List.is_empty new_value)
;;

let with_universe_cutoff (node : universe Incr.t) : universe Incr.t =
  Incr.set_cutoff node empty_universe_cutoff;
  node
;;

let ignore_flush (f : event list -> event list) : event list -> bool -> event list =
  fun evs _ -> f evs
;;

let ignore_flush2 (f : event list -> event list -> event list)
  : event list -> event list -> bool -> event list
  =
  fun a b _ -> f a b
;;

let sorted_keys (tbl : (string, _) Hashtbl.t) : string list =
  List.sort (Hashtbl.keys tbl) ~compare:String.compare
;;

(* The rows of a panel batch grouped by symbol, each symbol's rows in order. *)
let group (batch : panel) : (string, event list) Hashtbl.t =
  let tbl : (string, event list) Hashtbl.t = Hashtbl.create (module String) in
  List.iter batch ~f:(fun (sym, e) -> Hashtbl.add_multi tbl ~key:sym ~data:e);
  Hashtbl.map_inplace tbl ~f:List.rev;
  tbl
;;

let rows_of (tbl : (string, event list) Hashtbl.t) (sym : string) : event list =
  Option.value (Hashtbl.find tbl sym) ~default:[]
;;

(* A step for each symbol, made on the symbol's first row. *)
let panel_each
      ~(flush : bool Incr.t)
      (p : panel Incr.t)
      (make : unit -> event list -> bool -> event list)
  : panel Incr.t
  =
  let steps : (string, event list -> bool -> event list) Hashtbl.t =
    Hashtbl.create (module String)
  in
  with_panel_cutoff
    (Incr.map2 p flush ~f:(fun batch fl ->
       let out = ref [] in
       List.iter batch ~f:(fun (sym, e) ->
         let step = Hashtbl.find_or_add steps sym ~default:make in
         List.iter (step [ e ] false) ~f:(fun o -> out := (sym, o) :: !out));
       if fl
       then
         List.iter (sorted_keys steps) ~f:(fun sym ->
           let step = Hashtbl.find_exn steps sym in
           List.iter (step [] true) ~f:(fun o -> out := (sym, o) :: !out));
       List.rev !out))
;;

(* Two panels matched by symbol. A symbol only one side has meets no rows
   on the other. *)
let panel_pair
      ~(flush : bool Incr.t)
      (a : panel Incr.t)
      (b : panel Incr.t)
      (make : unit -> event list -> event list -> bool -> event list)
  : panel Incr.t
  =
  let steps : (string, event list -> event list -> bool -> event list) Hashtbl.t =
    Hashtbl.create (module String)
  in
  with_panel_cutoff
    (Incr.map3 a b flush ~f:(fun ba bb fl ->
       let ga = group ba in
       let gb = group bb in
       let out = ref [] in
       let run sym xs ys is_flush =
         let step = Hashtbl.find_or_add steps sym ~default:make in
         List.iter (step xs ys is_flush) ~f:(fun o -> out := (sym, o) :: !out)
       in
       let touched =
         List.dedup_and_sort ~compare:String.compare (Hashtbl.keys ga @ Hashtbl.keys gb)
       in
       List.iter touched ~f:(fun sym -> run sym (rows_of ga sym) (rows_of gb sym) false);
       if fl then List.iter (sorted_keys steps) ~f:(fun sym -> run sym [] [] true);
       List.rev !out))
;;

(* A panel beside a stream. The stream is used once for each symbol. With
   `reads = false` (arithmetic) a symbol sees the stream from its own first
   row on, so a symbol that turns up later is not handed earlier rows that
   exist only because it turns up. With `reads = true` (`asof`, `fill`) the
   stream is only looked up and the symbol sees all of it. The stream's
   history is kept so a symbol that arrives late can be given what it is
   entitled to. `stream_left` says the stream was the left operand. *)
let panel_stream_pair
      ~(flush : bool Incr.t)
      ~(reads : bool)
      ~(stream_left : bool)
      (p : panel Incr.t)
      (s : event list Incr.t)
      (make : unit -> event list -> event list -> bool -> event list)
  : panel Incr.t
  =
  let steps : (string, event list -> event list -> bool -> event list) Hashtbl.t =
    Hashtbl.create (module String)
  in
  let first_ts : (string, Int64.t) Hashtbl.t = Hashtbl.create (module String) in
  let history : event Queue.t = Queue.create () in
  let wanted sym (e : event) =
    let first = Hashtbl.find_exn first_ts sym in
    reads || Int64.(e.ts >= first)
  in
  with_panel_cutoff
    (Incr.map3 p s flush ~f:(fun bp bs fl ->
       let panel_side = group bp in
       let stream_side : (string, event list) Hashtbl.t = Hashtbl.create (module String) in
       if not (List.is_empty bs)
       then (
         List.iter (Hashtbl.keys steps) ~f:(fun sym ->
           Hashtbl.set stream_side ~key:sym ~data:(List.filter bs ~f:(wanted sym)));
         List.iter bs ~f:(Queue.enqueue history));
       Hashtbl.iteri panel_side ~f:(fun ~key:sym ~data:evs ->
         if not (Hashtbl.mem steps sym)
         then (
           Hashtbl.set first_ts ~key:sym ~data:(List.hd_exn evs).ts;
           Hashtbl.set steps ~key:sym ~data:(make ());
           Hashtbl.set
             stream_side
             ~key:sym
             ~data:(List.filter (Queue.to_list history) ~f:(wanted sym))));
       let out = ref [] in
       let run sym ps ss is_flush =
         let step = Hashtbl.find_exn steps sym in
         let res = if stream_left then step ss ps is_flush else step ps ss is_flush in
         List.iter res ~f:(fun o -> out := (sym, o) :: !out)
       in
       let touched =
         List.dedup_and_sort
           ~compare:String.compare
           (Hashtbl.keys panel_side @ Hashtbl.keys stream_side)
       in
       List.iter touched ~f:(fun sym ->
         let ps = rows_of panel_side sym in
         let ss = rows_of stream_side sym in
         if not (List.is_empty ps && List.is_empty ss) then run sym ps ss false);
       if fl then List.iter (sorted_keys steps) ~f:(fun sym -> run sym [] [] true);
       List.rev !out))
;;

(* The universe of symbols with a value at each bar. *)
let present (p : panel Incr.t) : universe Incr.t =
  with_universe_cutoff
    (Incr.map p ~f:(fun batch ->
       List.filter_map batch ~f:(fun (sym, e) ->
         if is_nan e.value then None else Some (sym, e.ts))))
;;

(* Every membership moved later by `by_ns`, or earlier if it is negative. *)
let move_universe (u : universe Incr.t) (by_ns : Int64.t) : universe Incr.t =
  with_universe_cutoff
    (Incr.map u ~f:(fun batch ->
       List.map batch ~f:(fun (sym, ts) -> sym, Int64.(ts + by_ns))))
;;

(* The n symbols with the largest values at each bar; equal values go to the
   symbol whose name sorts first, and a missing value is never chosen. *)
let top ~(flush : bool Incr.t) (p : panel Incr.t) (n : int) : universe Incr.t =
  let by_ts : (Int64.t, (string, float) Hashtbl.t) Hashtbl.t =
    Hashtbl.create (module Int64)
  in
  with_universe_cutoff
    (Incr.map2 p flush ~f:(fun batch fl ->
       List.iter batch ~f:(fun (sym, e) ->
         if not (is_nan e.value)
         then (
           let row =
             Hashtbl.find_or_add by_ts e.ts ~default:(fun () ->
               Hashtbl.create (module String))
           in
           Hashtbl.set row ~key:sym ~data:e.value));
       if (not fl) || n <= 0
       then []
       else (
         let times = List.sort (Hashtbl.keys by_ts) ~compare:Int64.compare in
         let chosen =
           List.concat_map times ~f:(fun t ->
             let ranked =
               List.sort
                 (Hashtbl.to_alist (Hashtbl.find_exn by_ts t))
                 ~compare:(fun (s1, v1) (s2, v2) ->
                   let c = Float.compare v2 v1 in
                   if c <> 0 then c else String.compare s1 s2)
             in
             List.map (List.take ranked n) ~f:(fun (sym, _) -> sym, t))
         in
         Hashtbl.clear by_ts;
         chosen)))
;;

(* Neumaier's compensated sum, for the group statistics of `across`. *)
let accurate_sum (vals : float list) : float =
  let s = ref 0.0 in
  let c = ref 0.0 in
  List.iter vals ~f:(fun v ->
    let t = !s +. v in
    if Float.(abs !s >= abs v)
    then c := !c +. (!s -. t +. v)
    else c := !c +. (v -. t +. !s);
    s := t);
  let r = !s +. !c in
  if Float.is_nan r && not (Float.is_nan !s) then !s else r
;;

(* The bars `across` compares, released at `flush`: each bar's row, sorted
   by symbol, and the symbols that are members there. *)
let across_bars ~(flush : bool Incr.t) (p : panel Incr.t) (u : universe Incr.t)
  : (Int64.t * (string * float) list * String.Hash_set.t) list Incr.t
  =
  let pbuf : (Int64.t, (string, float) Hashtbl.t) Hashtbl.t =
    Hashtbl.create (module Int64)
  in
  let ubuf : (Int64.t, String.Hash_set.t) Hashtbl.t = Hashtbl.create (module Int64) in
  Incr.map3 p u flush ~f:(fun bp bu fl ->
    List.iter bp ~f:(fun (sym, e) ->
      let row =
        Hashtbl.find_or_add pbuf e.ts ~default:(fun () -> Hashtbl.create (module String))
      in
      Hashtbl.set row ~key:sym ~data:e.value);
    List.iter bu ~f:(fun (sym, t) ->
      let members =
        Hashtbl.find_or_add ubuf t ~default:(fun () -> String.Hash_set.create ())
      in
      Hash_set.add members sym);
    if not fl
    then []
    else (
      let times = List.sort (Hashtbl.keys pbuf) ~compare:Int64.compare in
      let bars =
        List.map times ~f:(fun t ->
          let row =
            List.sort
              (Hashtbl.to_alist (Hashtbl.find_exn pbuf t))
              ~compare:(fun (a, _) (b, _) -> String.compare a b)
          in
          let members =
            match Hashtbl.find ubuf t with
            | Some m -> m
            | None -> String.Hash_set.create ()
          in
          t, row, members)
      in
      Hashtbl.clear pbuf;
      Hashtbl.clear ubuf;
      bars))
;;

let group_values row members =
  List.filter row ~f:(fun (sym, v) -> Hash_set.mem members sym && not (is_nan v))
;;

let low_high (vals : float list) : float * float =
  ( List.fold vals ~init:Float.infinity ~f:Float.min
  , List.fold vals ~init:Float.neg_infinity ~f:Float.max )
;;

(* `across` with "count", "sum" or "mean": one stream, a row at every bar
   any symbol has. A group whose values are all equal has exactly that mean. *)
let across_stream
      ~(flush : bool Incr.t)
      (p : panel Incr.t)
      (u : universe Incr.t)
      (how : string)
  : event list Incr.t
  =
  with_cutoff
    (Incr.map (across_bars ~flush p u) ~f:(fun bars ->
       List.map bars ~f:(fun (t, row, members) ->
         let vals = List.map (group_values row members) ~f:snd in
         let n = List.length vals in
         let value =
           match how with
           | "count" -> Float.of_int n
           | "sum" -> if n = 0 then Float.nan else accurate_sum vals
           | "mean" ->
             if n = 0
             then Float.nan
             else (
               let lo, hi = low_high vals in
               if Float.( = ) lo hi then lo else accurate_sum vals /. Float.of_int n)
           | _ -> Float.nan
         in
         { ts = t; value })))
;;

(* `across` with "rank", "demean" or "zscore": a panel with the rows of `p`,
   missing where the symbol is not in the group. A rank runs from 0 to 1,
   equal values share the mean of their places, and a group of one gets 0.5. *)
let across_panel
      ~(flush : bool Incr.t)
      (p : panel Incr.t)
      (u : universe Incr.t)
      (how : string)
  : panel Incr.t
  =
  with_panel_cutoff
    (Incr.map (across_bars ~flush p u) ~f:(fun bars ->
       List.concat_map bars ~f:(fun (t, row, members) ->
         let grp = group_values row members in
         let n = List.length grp in
         let result : (string, float) Hashtbl.t = Hashtbl.create (module String) in
         (if n > 0
          then (
            match how with
            | "rank" ->
              if n = 1
              then Hashtbl.set result ~key:(fst (List.hd_exn grp)) ~data:0.5
              else (
                let ordered =
                  Array.of_list
                    (List.stable_sort grp ~compare:(fun (_, a) (_, b) -> Float.compare a b))
                in
                let i = ref 0 in
                while !i < n do
                  let j = ref !i in
                  while !j + 1 < n && Float.( = ) (snd ordered.(!j + 1)) (snd ordered.(!i)) do
                    incr j
                  done;
                  let r = 0.5 *. Float.of_int (!i + !j) /. Float.of_int (n - 1) in
                  for k = !i to !j do
                    Hashtbl.set result ~key:(fst ordered.(k)) ~data:r
                  done;
                  i := !j + 1
                done)
            | "demean" | "zscore" ->
              let vals = List.map grp ~f:snd in
              let lo, hi = low_high vals in
              let mean =
                if Float.( = ) lo hi then lo else accurate_sum vals /. Float.of_int n
              in
              if String.equal how "demean"
              then List.iter grp ~f:(fun (sym, v) -> Hashtbl.set result ~key:sym ~data:(v -. mean))
              else if n >= 2
              then (
                let spread =
                  if Float.( = ) lo hi
                  then 0.0
                  else
                    Float.sqrt
                      (Float.max
                         0.0
                         (accurate_sum (List.map vals ~f:(fun v -> (v -. mean) *. (v -. mean)))
                          /. Float.of_int (n - 1)))
                in
                List.iter grp ~f:(fun (sym, v) ->
                  Hashtbl.set result ~key:sym ~data:((v -. mean) /. spread)))
            | _ -> ()));
         List.map row ~f:(fun (sym, _) ->
           ( sym
           , { ts = t; value = Option.value (Hashtbl.find result sym) ~default:Float.nan } )))))
;;
