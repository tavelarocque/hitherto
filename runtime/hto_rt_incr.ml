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
 *   - Each DAG node carries a `{ rows; wm }` signal: `rows` are the rows
 *     emitted on this stabilization and `wm` is the watermark pulse when the
 *     node's watermark advanced. In live mode, watermarks flow through every
 *     operator so quiet bars close and `top` and `across` release each bar
 *     as soon as its inputs' watermarks reach it.
 *
 * Every operator is written once as a step function (`*_step`): state in
 * closures, a batch of rows and an optional watermark in, a signal out. A
 * stream operator is that step inside one `Incr.t` node. A panel operator
 * keeps one step per symbol, created when the symbol's first row arrives,
 * inside one `Incr.t` node per panel (see "Panels and universes" at the end
 * of this file).
 *)

open Core
module Incr = Incremental.Make ()

type event =
  { ts : Int64.t
  ; value : float
  }

type panel = (string * event) list
type universe = (string * Int64.t) list

type 'a signal =
  { rows : 'a
  ; wm : Int64.t option
  }

type stream_sig = event list signal
type panel_sig = panel signal
type universe_sig = universe signal

let signal_rows (s : 'a signal) : 'a = s.rows
let is_nan = Float.is_nan

let empty_signal_cutoff () : 'a list signal Incr.Cutoff.t =
  Incr.Cutoff.create (fun ~old_value ~new_value ->
    List.is_empty old_value.rows
    && List.is_empty new_value.rows
    && Option.equal Int64.equal old_value.wm new_value.wm)
;;

let with_cutoff (node : 'a list signal Incr.t) : 'a list signal Incr.t =
  Incr.set_cutoff node (empty_signal_cutoff ());
  node
;;

(* Rows held for lateness. In live mode with a lateness of L nanoseconds a row
   may come up to L earlier than the latest row seen. It waits here and goes
   in, in time order, once the latest row is L past it, so the operators still
   see rows in time order. Rows with equal times go in in the order they came.
   A row before the floor (the latest row less L, or the latest row let in if
   that is later) is refused and nothing changes. A binary heap on (ts, seq). *)
module Late_rows = struct
  type row =
    { ts : Int64.t
    ; seq : int
    ; input : int
    ; sym : string
    ; value : float
    }

  type t =
    { mutable heap : row array
    ; mutable size : int
    ; mutable seq : int
    ; mutable lateness : Int64.t
    ; mutable max : Int64.t option
    }

  let create () = { heap = [||]; size = 0; seq = 0; lateness = 0L; max = None }
  let lateness t = t.lateness

  let set_lateness t ns =
    if Int64.(ns < 0L)
    then invalid_arg (Printf.sprintf "lateness must not be negative, got %Ld" ns);
    t.lateness <- ns
  ;;

  let is_empty t = t.size = 0

  (* The latest row less the lateness, or the least time if no row came yet. *)
  let frontier t =
    match t.max with
    | None -> Int64.min_value
    | Some m ->
      if Int64.(m < min_value + t.lateness) then Int64.min_value else Int64.(m - t.lateness)
  ;;

  let earlier a b = Int64.(a.ts < b.ts) || (Int64.(a.ts = b.ts) && a.seq < b.seq)

  let swap h i j =
    let x = h.(i) in
    h.(i) <- h.(j);
    h.(j) <- x
  ;;

  let hold t ~ts ~input ~sym ~value ~clock =
    let floor = frontier t in
    let floor =
      match clock with
      | Some c when Int64.(c > floor) -> c
      | _ -> floor
    in
    if (Option.is_some t.max || Option.is_some clock) && Int64.(ts < floor)
    then
      invalid_arg
        (Printf.sprintf
           "live mode takes rows at most %Ld ns late: got %Ld, but rows before %Ld are closed"
           t.lateness
           ts
           floor);
    let r = { ts; seq = t.seq; input; sym; value } in
    t.seq <- t.seq + 1;
    if t.size = Array.length t.heap
    then (
      let h = Array.create ~len:(Int.max 16 (2 * t.size)) r in
      Array.blit ~src:t.heap ~src_pos:0 ~dst:h ~dst_pos:0 ~len:t.size;
      t.heap <- h);
    t.heap.(t.size) <- r;
    let i = ref t.size in
    t.size <- t.size + 1;
    while !i > 0 && earlier t.heap.(!i) t.heap.((!i - 1) / 2) do
      swap t.heap !i ((!i - 1) / 2);
      i := (!i - 1) / 2
    done;
    match t.max with
    | Some m when Int64.(ts <= m) -> ()
    | _ -> t.max <- Some ts
  ;;

  (* The earliest held row if it is at or before [upto]. *)
  let pop_upto t upto =
    if t.size = 0 || Int64.(t.heap.(0).ts > upto)
    then None
    else (
      let top = t.heap.(0) in
      t.size <- t.size - 1;
      t.heap.(0) <- t.heap.(t.size);
      let i = ref 0 in
      let go = ref true in
      while !go do
        let l = (2 * !i) + 1 in
        let r = l + 1 in
        let m = ref !i in
        if l < t.size && earlier t.heap.(l) t.heap.(!m) then m := l;
        if r < t.size && earlier t.heap.(r) t.heap.(!m) then m := r;
        if !m = !i
        then go := false
        else (
          swap t.heap !i !m;
          i := !m)
      done;
      Some top)
  ;;
end

let update_wm_ref (r : Int64.t option ref) (w : Int64.t) : unit =
  match !r with
  | None -> r := Some w
  | Some cur -> if Int64.(w > cur) then r := Some w
;;

let make_wm_tracker () =
  let cur_wm = ref None in
  let note_events (evs : event list) =
    List.iter evs ~f:(fun (e : event) -> update_wm_ref cur_wm e.ts)
  in
  let advance (w_opt : Int64.t option) : Int64.t option =
    match w_opt with
    | None -> None
    | Some w ->
      (match !cur_wm with
       | None ->
         cur_wm := Some w;
         Some w
       | Some cw when Int64.(w > cw) ->
         cur_wm := Some w;
         Some w
       | Some _ -> None)
  in
  let current () = !cur_wm in
  note_events, advance, current
;;

let make_panel_wm_tracker () =
  let cur_wm = ref None in
  let advance (w_opt : Int64.t option) : Int64.t option =
    match w_opt with
    | None -> None
    | Some w ->
      (match !cur_wm with
       | None ->
         cur_wm := Some w;
         Some w
       | Some cw when Int64.(w > cw) ->
         cur_wm := Some w;
         Some w
       | Some _ -> None)
  in
  advance
;;

type unary_step =
  { run : event list -> Int64.t option -> bool -> stream_sig
  ; wm : unit -> Int64.t option
  ; wm_offset : Int64.t
  }

type binary_step =
  { run2 :
      event list -> event list -> Int64.t option -> Int64.t option -> bool -> stream_sig
  ; wm2 : unit -> Int64.t option
  }

let pass_wm (f : event list -> event list) : unary_step =
  let note_events, advance, current = make_wm_tracker () in
  { run =
      (fun evs wm_in _fl ->
        let rows = f evs in
        note_events rows;
        let wm = advance wm_in in
        { rows; wm })
  ; wm = current
  ; wm_offset = 0L
  }
;;

let unary_node (step : unary_step) (s : stream_sig Incr.t) : stream_sig Incr.t =
  with_cutoff (Incr.map s ~f:(fun sg -> step.run sg.rows sg.wm false))
;;

let unary_flush_node ~(flush : bool Incr.t) (step : unary_step) (s : stream_sig Incr.t)
  : stream_sig Incr.t
  =
  with_cutoff (Incr.map2 s flush ~f:(fun sg fl -> step.run sg.rows sg.wm fl))
;;

let binary_flush_node
      ~(flush : bool Incr.t)
      (step : binary_step)
      (a : stream_sig Incr.t)
      (b : stream_sig Incr.t)
  : stream_sig Incr.t
  =
  with_cutoff
    (Incr.map3 a b flush ~f:(fun sa sb fl -> step.run2 sa.rows sb.rows sa.wm sb.wm fl))
;;

let input_stream ~(wm : Int64.t option Incr.t) (s : event list Incr.t) : stream_sig Incr.t =
  let note_events, advance, _ = make_wm_tracker () in
  with_cutoff
    (Incr.map2 s wm ~f:(fun evs wm_in ->
       note_events evs;
       let wm_out = advance wm_in in
       { rows = evs; wm = wm_out }))
;;

let input_panel ~(wm : Int64.t option Incr.t) (p : panel Incr.t) : panel_sig Incr.t =
  let advance = make_panel_wm_tracker () in
  with_cutoff
    (Incr.map2 p wm ~f:(fun batch wm_in ->
       let wm_out = advance wm_in in
       { rows = batch; wm = wm_out }))
;;

let input_universe ~(wm : Int64.t option Incr.t) (u : universe Incr.t) : universe_sig Incr.t
  =
  let advance = make_panel_wm_tracker () in
  with_cutoff
    (Incr.map2 u wm ~f:(fun batch wm_in ->
       let wm_out = advance wm_in in
       { rows = batch; wm = wm_out }))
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

let neg (s : stream_sig Incr.t) : stream_sig Incr.t =
  unary_node (pass_wm neg_step) s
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

let binop_scalar (s : stream_sig Incr.t) (c : float) (op : char) (scalar_left : bool)
  : stream_sig Incr.t
  =
  unary_node (pass_wm (binop_scalar_step c op scalar_left)) s
;;

let binop_step (op : char) : binary_step =
  let qa : event Queue.t = Queue.create () in
  let qb : event Queue.t = Queue.create () in
  let lwm = ref None in
  let rwm = ref None in
  let note_events, advance, current = make_wm_tracker () in
  let rwm_ge t =
    match !rwm with
    | Some r -> Int64.(t <= r)
    | None -> false
  in
  let lwm_ge t =
    match !lwm with
    | Some l -> Int64.(t <= l)
    | None -> false
  in
  { run2 =
      (fun ea eb wma wmb fl ->
        List.iter ea ~f:(fun e ->
          update_wm_ref lwm e.ts;
          Queue.enqueue qa e);
        List.iter eb ~f:(fun e ->
          update_wm_ref rwm e.ts;
          Queue.enqueue qb e);
        Option.iter wma ~f:(update_wm_ref lwm);
        Option.iter wmb ~f:(update_wm_ref rwm);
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
          | Some x, None when fl || rwm_ge x.ts ->
            ignore (Queue.dequeue_exn qa);
            out := { ts = x.ts; value = Float.nan } :: !out
          | None, Some y when fl || lwm_ge y.ts ->
            ignore (Queue.dequeue_exn qb);
            out := { ts = y.ts; value = Float.nan } :: !out
          | _ -> stop := true
        done;
        let rows = List.rev !out in
        note_events rows;
        let wm_candidate =
          if Option.is_some wma || Option.is_some wmb
          then (
            match !lwm, !rwm with
            | Some l, Some r -> Some (Int64.min l r)
            | _ -> None)
          else None
        in
        let wm = advance wm_candidate in
        { rows; wm })
  ; wm2 = current
  }
;;

let binop
      ~(flush : bool Incr.t)
      (a : stream_sig Incr.t)
      (b : stream_sig Incr.t)
      (op : char)
  : stream_sig Incr.t
  =
  binary_flush_node ~flush (binop_step op) a b
;;

let shift_step (by_ns : Int64.t) : unary_step =
  let note_events, advance, current = make_wm_tracker () in
  { run =
      (fun evs wm_in _fl ->
        let rows = List.map evs ~f:(fun e -> { e with ts = Int64.(e.ts + by_ns) }) in
        note_events rows;
        let wm = advance (Option.map wm_in ~f:(fun w -> Int64.(w + by_ns))) in
        { rows; wm })
  ; wm = current
  ; wm_offset = by_ns
  }
;;

let shift (s : stream_sig Incr.t) (by_ns : Int64.t) : stream_sig Incr.t =
  unary_node (shift_step by_ns) s
;;

let fill_scalar_step (c : float) : event list -> event list =
  fun evs ->
       List.map evs ~f:(fun e ->
         if is_nan e.value then { e with value = c } else e)
;;

let fill_scalar (s : stream_sig Incr.t) (c : float) : stream_sig Incr.t =
  unary_node (pass_wm (fill_scalar_step c)) s
;;

let fill_stream_step () : binary_step =
  let qs : event Queue.t = Queue.create () in
  let qb : event Queue.t = Queue.create () in
  let lwm = ref None in
  let rwm = ref None in
  let note_events, advance, current = make_wm_tracker () in
  let rwm_ge t =
    match !rwm with
    | Some r -> Int64.(t <= r)
    | None -> false
  in
  { run2 =
      (fun es eb wma wmb fl ->
        List.iter es ~f:(fun e ->
          update_wm_ref lwm e.ts;
          Queue.enqueue qs e);
        List.iter eb ~f:(fun e ->
          update_wm_ref rwm e.ts;
          Queue.enqueue qb e);
        Option.iter wma ~f:(update_wm_ref lwm);
        Option.iter wmb ~f:(update_wm_ref rwm);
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
              | None when fl || rwm_ge x.ts ->
                ignore (Queue.dequeue_exn qs);
                out := { x with value = Float.nan } :: !out
              | None -> stop := true)
        done;
        let rows = List.rev !out in
        note_events rows;
        let wm_candidate =
          if Option.is_some wma || Option.is_some wmb
          then (
            match !lwm, !rwm with
            | Some l, Some r -> Some (Int64.min l r)
            | _ -> None)
          else None
        in
        let wm = advance wm_candidate in
        { rows; wm })
  ; wm2 = current
  }
;;

let fill_stream
      ~(flush : bool Incr.t)
      (s : stream_sig Incr.t)
      (b : stream_sig Incr.t)
  : stream_sig Incr.t
  =
  binary_flush_node ~flush (fill_stream_step ()) s b
;;

let asof_step () : binary_step =
  let qa : Int64.t Queue.t = Queue.create () in
  let qb : event Queue.t = Queue.create () in
  let has_last = ref false in
  let last_val = ref Float.nan in
  let lwm = ref None in
  let rwm = ref None in
  let note_events, advance, current = make_wm_tracker () in
  let rwm_ge t =
    match !rwm with
    | Some r -> Int64.(t <= r)
    | None -> false
  in
  { run2 =
      (fun ec eb wma wmb fl ->
        List.iter ec ~f:(fun e ->
          update_wm_ref lwm e.ts;
          Queue.enqueue qa e.ts);
        List.iter eb ~f:(fun e ->
          update_wm_ref rwm e.ts;
          Queue.enqueue qb e);
        Option.iter wma ~f:(update_wm_ref lwm);
        Option.iter wmb ~f:(update_wm_ref rwm);
        let out = ref [] in
        let stop = ref false in
        while not !stop do
          match Queue.peek qa with
          | None -> stop := true
          | Some ta ->
            if not (fl || rwm_ge ta)
            then stop := true
            else (
              ignore (Queue.dequeue_exn qa);
              while
                match Queue.peek qb with
                | Some y -> Int64.(y.ts <= ta)
                | None -> false
              do
                let y = Queue.dequeue_exn qb in
                last_val := y.value;
                has_last := true
              done;
              out := { ts = ta; value = (if !has_last then !last_val else Float.nan) } :: !out)
        done;
        let rows = List.rev !out in
        note_events rows;
        let wm_candidate =
          if Option.is_some wma || Option.is_some wmb
          then (
            match !lwm, !rwm with
            | Some l, Some r -> Some (Int64.min l r)
            | _ -> None)
          else None
        in
        let wm = advance wm_candidate in
        { rows; wm })
  ; wm2 = current
  }
;;

let asof
      ~(flush : bool Incr.t)
      (clock : stream_sig Incr.t)
      (b : stream_sig Incr.t)
  : stream_sig Incr.t
  =
  binary_flush_node ~flush (asof_step ()) clock b
;;

let bar_step ?end_ns (width_ns : Int64.t) (how : string) (stamp : string) : unary_step =
  let extend_to_end = Option.is_some end_ns in
  let offset = if String.equal stamp "at_start" then Int64.neg width_ns else 0L in
  let empty_val = if String.equal how "count" then 0.0 else Float.nan in
  let cur_end = ref None in
  let last_end = ref None in
  let note_events, advance, current = make_wm_tracker () in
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
  let emit_bar out bar_end v =
    last_end := Some bar_end;
    out := { ts = Int64.(bar_end + offset); value = v } :: !out
  in
  let fill_empty_before out target_end =
    match !last_end with
    | None -> ()
    | Some le ->
      let next_b = ref Int64.(le + width_ns) in
      while Int64.(!next_b < target_end) do
        emit_bar out !next_b empty_val;
        next_b := Int64.(!next_b + width_ns)
      done
  in
  { run =
      (fun evs wm_in fl ->
        let out = ref [] in
        List.iter evs ~f:(fun e ->
          let b_end = ceil_div_mul e.ts width_ns in
          match !cur_end with
          | None ->
            fill_empty_before out b_end;
            cur_end := Some b_end;
            reset_bar ();
            add_val e.value
          | Some ce when Int64.(b_end = ce) -> add_val e.value
          | Some ce ->
            emit_bar out ce (finalize_bar ());
            reset_bar ();
            fill_empty_before out b_end;
            cur_end := Some b_end;
            add_val e.value);
        let wm_candidate =
          match wm_in with
          | None -> None
          | Some wm_ns ->
            (* A watermark W says every row stamped at or before W has arrived,
               so a bar ending at or before W is complete. *)
            (match !cur_end with
             | Some ce when Int64.(wm_ns >= ce) ->
               emit_bar out ce (finalize_bar ());
               reset_bar ();
               cur_end := None
             | _ -> ());
            if extend_to_end
            then (
              (* A panel's bars run on through quiet time, as in the batch
                 runtime, but only once that time has passed. *)
              (match !cur_end, !last_end with
               | None, Some le ->
                 let b = ref Int64.(le + width_ns) in
                 while Int64.(!b <= wm_ns) do
                   emit_bar out !b empty_val;
                   b := Int64.(!b + width_ns)
                 done
               | _ -> ());
              Some Int64.(wm_ns + offset))
            else (
              match !last_end with
              | Some le -> Some Int64.(le + offset)
              | None -> None)
        in
        (match fl, !cur_end with
         | true, Some ce ->
           emit_bar out ce (finalize_bar ());
           cur_end := None;
           reset_bar ()
         | _ -> ());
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
               emit_bar out !b empty_val;
               b := Int64.(!b + width_ns)
             done)
         | _ -> ());
        let rows = List.rev !out in
        note_events rows;
        let wm = advance wm_candidate in
        { rows; wm })
  ; wm = current
  ; wm_offset = offset
  }
;;

let bar
      ~(flush : bool Incr.t)
      (s : stream_sig Incr.t)
      (width_ns : Int64.t)
      (how : string)
      (stamp : string)
  : stream_sig Incr.t
  =
  unary_flush_node ~flush (bar_step width_ns how stamp) s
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
      (s : stream_sig Incr.t)
      (width_ns : Int64.t)
      (how : string)
      (min_count : int option)
  : stream_sig Incr.t
  =
  unary_node (pass_wm (rolling_step width_ns how min_count)) s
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

let paired_step (width_ns : Int64.t) (how : string) (min_count : int option) : binary_step =
  let least =
    match min_count with
    | Some mc -> Int.max 2 mc
    | None -> 2
  in
  let qa : event Queue.t = Queue.create () in
  let qb : event Queue.t = Queue.create () in
  let lwm = ref None in
  let rwm = ref None in
  let note_events, advance, current = make_wm_tracker () in
  let rwm_ge t =
    match !rwm with
    | Some r -> Int64.(t <= r)
    | None -> false
  in
  let lwm_ge t =
    match !lwm with
    | Some l -> Int64.(t <= l)
    | None -> false
  in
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
  { run2 =
      (fun ea eb wma wmb fl ->
       List.iter ea ~f:(fun e ->
         update_wm_ref lwm e.ts;
         Queue.enqueue qa e);
       List.iter eb ~f:(fun e ->
         update_wm_ref rwm e.ts;
         Queue.enqueue qb e);
       Option.iter wma ~f:(update_wm_ref lwm);
       Option.iter wmb ~f:(update_wm_ref rwm);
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
         | Some x, None when fl || rwm_ge x.ts ->
           ignore (Queue.dequeue_exn qa);
           push_aligned out x.ts x.value Float.nan
         | None, Some y when fl || lwm_ge y.ts ->
           ignore (Queue.dequeue_exn qb);
           push_aligned out y.ts Float.nan y.value
         | _ -> stop := true
       done;
       let rows = List.rev !out in
       note_events rows;
       let wm_candidate =
         if Option.is_some wma || Option.is_some wmb
         then (
           match !lwm, !rwm with
           | Some l, Some r -> Some (Int64.min l r)
           | _ -> None)
         else None
       in
       let wm = advance wm_candidate in
       { rows; wm })
  ; wm2 = current
  }
;;

let paired
      ~(flush : bool Incr.t)
      (a : stream_sig Incr.t)
      (b : stream_sig Incr.t)
      (width_ns : Int64.t)
      (how : string)
      (min_count : int option)
  : stream_sig Incr.t
  =
  binary_flush_node ~flush (paired_step width_ns how min_count) a b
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

let ewm (s : stream_sig Incr.t) (halflife_ns : Int64.t) (how : string) : stream_sig Incr.t
  =
  unary_node (pass_wm (ewm_step halflife_ns how)) s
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

let zscore_expanding (s : stream_sig Incr.t) : stream_sig Incr.t =
  unary_node (pass_wm (zscore_expanding_step ())) s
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

let minmax_expanding (s : stream_sig Incr.t) : stream_sig Incr.t =
  unary_node (pass_wm (minmax_expanding_step ())) s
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

let unary_math (s : stream_sig Incr.t) (op : string) : stream_sig Incr.t =
  unary_node (pass_wm (unary_math_step op)) s
;;

(* As pandas' Series.clip: both bounds are compared with the value itself,
   the upper first, and a missing bound does not clip. *)
let clip_value (v : float) (lo : float) (hi : float) : float =
  if is_nan v
  then Float.nan
  else if (not (is_nan hi)) && Float.( > ) v hi
  then hi
  else if (not (is_nan lo)) && Float.( < ) v lo
  then lo
  else v
;;

let clip_scalar_step (lo : float) (hi : float) : event list -> event list =
  fun evs ->
       List.map evs ~f:(fun e ->
         let v = e.value in
         { e with value = clip_value v lo hi })
;;

let clip_scalar (s : stream_sig Incr.t) (lo : float) (hi : float) : stream_sig Incr.t =
  unary_node (pass_wm (clip_scalar_step lo hi)) s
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
      (s : stream_sig Incr.t)
      (c : float)
      (op : string)
      (scalar_left : bool)
  : stream_sig Incr.t
  =
  unary_node (pass_wm (cmp_stream_scalar_step c op scalar_left)) s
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

let where_scalar (cond : stream_sig Incr.t) (a : float) (b : float) : stream_sig Incr.t =
  unary_node (pass_wm (where_scalar_step a b)) cond
;;

(* The reach of a series: how far its rows can go, worked out from the end
   of the sample. Every bar runs to the reach of what it bars (docs/53).
   Int64.min_value stands for a sample with no rows, and stays so. *)
let reach_moved (m : Int64.t) (by : Int64.t) : Int64.t =
  if Int64.equal m Int64.min_value then m else Int64.(m + by)
;;

let reach_barred (m : Int64.t) (width_ns : Int64.t) (at_start : bool) : Int64.t =
  if Int64.equal m Int64.min_value
  then m
  else (
    let e = ceil_div_mul m width_ns in
    if at_start then Int64.(e - width_ns) else e)
;;

let reach_latest (ms : Int64.t list) : Int64.t = List.fold ms ~init:Int64.min_value ~f:Int64.max

let bar_until
      ~(flush : bool Incr.t)
      ~(end_ns : unit -> Int64.t)
      (s : stream_sig Incr.t)
      (width_ns : Int64.t)
      (how : string)
      (stamp : string)
  : stream_sig Incr.t
  =
  unary_flush_node ~flush (bar_step ~end_ns width_ns how stamp) s
;;

(* ---------------------------------------------------------------------- *)
(* Panels and universes                                                    *)
(*                                                                         *)
(* A panel batch is the rows one stabilization produced, each tagged with  *)
(* its symbol, in order. A universe batch is (symbol, bar) memberships.    *)
(* These follow `runtime/hto_rt_stream.py` operator for operator: every    *)
(* node propagates a watermark so bars of quiet symbols close and `top`    *)
(* and `across` release each bar as soon as its inputs' watermarks reach   *)
(* it, before `flush`.                                                     *)
(* ---------------------------------------------------------------------- *)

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

(* A panel's watermark: the bound for symbols not seen yet, capped by each
   symbol's own. A symbol with no watermark yet holds the panel back. *)
let panel_wm (bound : Int64.t) (steps : (string, 'a) Hashtbl.t) (get_wm : 'a -> Int64.t option)
  : Int64.t option
  =
  Hashtbl.fold steps ~init:(Some bound) ~f:(fun ~key:_ ~data:st acc ->
    match acc, get_wm st with
    | None, _ | _, None -> None
    | Some a, Some b -> Some (Int64.min a b))
;;

(* A step for each symbol, made on the symbol's first row. *)
let panel_each
      ~(flush : bool Incr.t)
      (p : panel_sig Incr.t)
      (make : unit -> unary_step)
  : panel_sig Incr.t
  =
  let steps : (string, unary_step) Hashtbl.t = Hashtbl.create (module String) in
  let offset = (make ()).wm_offset in
  let advance_panel_wm = make_panel_wm_tracker () in
  with_cutoff
    (Incr.map2 p flush ~f:(fun sp fl ->
       let out = ref [] in
       List.iter sp.rows ~f:(fun (sym, e) ->
         let step = Hashtbl.find_or_add steps sym ~default:make in
         let res = step.run [ e ] None false in
         List.iter res.rows ~f:(fun o -> out := (sym, o) :: !out));
       let wm_out =
         match sp.wm with
         | None -> None
         | Some wm_ns ->
           Hashtbl.iteri steps ~f:(fun ~key:sym ~data:step ->
             let res = step.run [] (Some wm_ns) false in
             List.iter res.rows ~f:(fun o -> out := (sym, o) :: !out));
           advance_panel_wm (panel_wm Int64.(wm_ns + offset) steps (fun st -> st.wm ()))
       in
       if fl
       then
         List.iter (sorted_keys steps) ~f:(fun sym ->
           let step = Hashtbl.find_exn steps sym in
           let res = step.run [] None true in
           List.iter res.rows ~f:(fun o -> out := (sym, o) :: !out));
       { rows = List.rev !out; wm = wm_out }))
;;

(* Two panels matched by symbol. A symbol only one side has meets no rows
   on the other. *)
let panel_pair
      ~(flush : bool Incr.t)
      (a : panel_sig Incr.t)
      (b : panel_sig Incr.t)
      (make : unit -> binary_step)
  : panel_sig Incr.t
  =
  let steps : (string, binary_step) Hashtbl.t = Hashtbl.create (module String) in
  let lwm = ref None in
  let rwm = ref None in
  let advance_panel_wm = make_panel_wm_tracker () in
  with_cutoff
    (Incr.map3 a b flush ~f:(fun sa sb fl ->
       let out = ref [] in
       let run sym xs ys wma wmb is_flush =
         let step = Hashtbl.find_or_add steps sym ~default:make in
         let res = step.run2 xs ys wma wmb is_flush in
         List.iter res.rows ~f:(fun o -> out := (sym, o) :: !out)
       in
       if (not (List.is_empty sa.rows)) || not (List.is_empty sb.rows)
       then (
         let ga = group sa.rows in
         let gb = group sb.rows in
         let touched =
           List.dedup_and_sort ~compare:String.compare (Hashtbl.keys ga @ Hashtbl.keys gb)
         in
         List.iter touched ~f:(fun sym ->
           run sym (rows_of ga sym) (rows_of gb sym) None None false));
       let wm_out =
         if Option.is_some sa.wm || Option.is_some sb.wm
         then (
           Option.iter sa.wm ~f:(update_wm_ref lwm);
           Option.iter sb.wm ~f:(update_wm_ref rwm);
           Hashtbl.iteri steps ~f:(fun ~key:sym ~data:step ->
             let res = step.run2 [] [] sa.wm sb.wm false in
             List.iter res.rows ~f:(fun o -> out := (sym, o) :: !out));
           match !lwm, !rwm with
           | Some l, Some r ->
             advance_panel_wm (panel_wm (Int64.min l r) steps (fun st -> st.wm2 ()))
           | _ -> None)
         else None
       in
       if fl
       then List.iter (sorted_keys steps) ~f:(fun sym -> run sym [] [] None None true);
       { rows = List.rev !out; wm = wm_out }))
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
      (p : panel_sig Incr.t)
      (s : stream_sig Incr.t)
      (make : unit -> binary_step)
  : panel_sig Incr.t
  =
  let steps : (string, binary_step) Hashtbl.t = Hashtbl.create (module String) in
  let first_ts : (string, Int64.t) Hashtbl.t = Hashtbl.create (module String) in
  let history : event Queue.t = Queue.create () in
  let pwm = ref None in
  let swm = ref None in
  let advance_panel_wm = make_panel_wm_tracker () in
  let wanted sym (e : event) =
    let first = Hashtbl.find_exn first_ts sym in
    reads || Int64.(e.ts >= first)
  in
  let run_with out sym step ps ss w_panel w_stream is_flush =
    let res =
      if stream_left
      then step.run2 ss ps w_stream w_panel is_flush
      else step.run2 ps ss w_panel w_stream is_flush
    in
    List.iter res.rows ~f:(fun o -> out := (sym, o) :: !out)
  in
  with_cutoff
    (Incr.map3 p s flush ~f:(fun sp ss_sig fl ->
       let bp = sp.rows in
       let bs = ss_sig.rows in
       let out = ref [] in
       if not (List.is_empty bs)
       then (
         List.iter bs ~f:(fun e ->
           update_wm_ref swm e.ts;
           Queue.enqueue history e);
         Hashtbl.iteri steps ~f:(fun ~key:sym ~data:step ->
           let ss = List.filter bs ~f:(wanted sym) in
           if not (List.is_empty ss) then run_with out sym step [] ss None None false));
       if not (List.is_empty bp)
       then (
         let panel_side = group bp in
         List.iter (sorted_keys panel_side) ~f:(fun sym ->
           let ps = rows_of panel_side sym in
           let step =
             match Hashtbl.find steps sym with
             | Some st -> st
             | None ->
               Hashtbl.set first_ts ~key:sym ~data:(List.hd_exn ps).ts;
               let st = make () in
               Hashtbl.set steps ~key:sym ~data:st;
               let hist = List.filter (Queue.to_list history) ~f:(wanted sym) in
               if (not (List.is_empty hist)) || Option.is_some !swm
               then run_with out sym st [] hist None !swm false;
               st
           in
           run_with out sym step ps [] None None false));
       let wm_out =
         if Option.is_some sp.wm || Option.is_some ss_sig.wm
         then (
           Option.iter sp.wm ~f:(update_wm_ref pwm);
           Option.iter ss_sig.wm ~f:(update_wm_ref swm);
           Hashtbl.iteri steps ~f:(fun ~key:sym ~data:step ->
             run_with out sym step [] [] sp.wm ss_sig.wm false);
           match !pwm, !swm with
           | Some pw, Some sw ->
             advance_panel_wm (panel_wm (Int64.min pw sw) steps (fun st -> st.wm2 ()))
           | _ -> None)
         else None
       in
       if fl
       then
         List.iter (sorted_keys steps) ~f:(fun sym ->
           let step = Hashtbl.find_exn steps sym in
           run_with out sym step [] [] None None true);
       { rows = List.rev !out; wm = wm_out }))
;;

(* The universe of symbols with a value at each bar. *)
let present (p : panel_sig Incr.t) : universe_sig Incr.t =
  let advance_wm = make_panel_wm_tracker () in
  with_cutoff
    (Incr.map p ~f:(fun sp ->
       let rows =
         List.filter_map sp.rows ~f:(fun (sym, e) ->
           if is_nan e.value then None else Some (sym, e.ts))
       in
       let wm = advance_wm sp.wm in
       { rows; wm }))
;;

(* Every membership moved later by `by_ns`, or earlier if it is negative. *)
let move_universe (u : universe_sig Incr.t) (by_ns : Int64.t) : universe_sig Incr.t =
  let advance_wm = make_panel_wm_tracker () in
  with_cutoff
    (Incr.map u ~f:(fun su ->
       let rows = List.map su.rows ~f:(fun (sym, ts) -> sym, Int64.(ts + by_ns)) in
       let wm = advance_wm (Option.map su.wm ~f:(fun w -> Int64.(w + by_ns))) in
       { rows; wm }))
;;

(* The n symbols with the largest values at each bar; equal values go to the
   symbol whose name sorts first, and a missing value is never chosen. *)
let top ~(flush : bool Incr.t) (p : panel_sig Incr.t) (n : int) : universe_sig Incr.t =
  let by_ts : (Int64.t, (string, float) Hashtbl.t) Hashtbl.t =
    Hashtbl.create (module Int64)
  in
  let advance_wm = make_panel_wm_tracker () in
  let emit_bar t =
    let tbl = Hashtbl.find_and_remove by_ts t |> Option.value_exn in
    if n <= 0
    then []
    else (
      let ranked =
        List.sort
          (Hashtbl.to_alist tbl)
          ~compare:(fun (s1, v1) (s2, v2) ->
            let c = Float.compare v2 v1 in
            if c <> 0 then c else String.compare s1 s2)
      in
      List.map (List.take ranked n) ~f:(fun (sym, _) -> sym, t))
  in
  with_cutoff
    (Incr.map2 p flush ~f:(fun sp fl ->
       List.iter sp.rows ~f:(fun (sym, e) ->
         if not (is_nan e.value)
         then (
           let row =
             Hashtbl.find_or_add by_ts e.ts ~default:(fun () ->
               Hashtbl.create (module String))
           in
           Hashtbl.set row ~key:sym ~data:e.value));
       let ready_times =
         if fl
         then List.sort (Hashtbl.keys by_ts) ~compare:Int64.compare
         else (
           match sp.wm with
           | Some wm_ns ->
             List.sort
               (List.filter (Hashtbl.keys by_ts) ~f:(fun t -> Int64.(t <= wm_ns)))
               ~compare:Int64.compare
           | None -> [])
       in
       let chosen = List.concat_map ready_times ~f:emit_bar in
       let wm = advance_wm sp.wm in
       { rows = chosen; wm }))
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

(* The bars `across` compares, released as soon as the watermarks of both
   inputs reach them (or at `flush`): each bar's row, sorted by symbol, and
   the symbols that are members there. *)
let across_bars ~(flush : bool Incr.t) (p : panel_sig Incr.t) (u : universe_sig Incr.t)
  : (Int64.t * (string * float) list * String.Hash_set.t) list signal Incr.t
  =
  let pbuf : (Int64.t, (string, float) Hashtbl.t) Hashtbl.t =
    Hashtbl.create (module Int64)
  in
  let ubuf : (Int64.t, String.Hash_set.t) Hashtbl.t = Hashtbl.create (module Int64) in
  let pwm = ref None in
  let uwm = ref None in
  with_cutoff
    (Incr.map3 p u flush ~f:(fun sp su fl ->
       List.iter sp.rows ~f:(fun (sym, e) ->
         let row =
           Hashtbl.find_or_add pbuf e.ts ~default:(fun () ->
             Hashtbl.create (module String))
         in
         Hashtbl.set row ~key:sym ~data:e.value);
       List.iter su.rows ~f:(fun (sym, t) ->
         let members =
           Hashtbl.find_or_add ubuf t ~default:(fun () -> String.Hash_set.create ())
         in
         Hash_set.add members sym);
       let wm_moved = Option.is_some sp.wm || Option.is_some su.wm in
       Option.iter sp.wm ~f:(update_wm_ref pwm);
       Option.iter su.wm ~f:(update_wm_ref uwm);
       let limit_opt =
         match !pwm, !uwm with
         | Some pw, Some uw -> Some (Int64.min pw uw)
         | _ -> None
       in
       let ready_times =
         if fl
         then List.sort (Hashtbl.keys pbuf) ~compare:Int64.compare
         else if wm_moved
         then (
           match limit_opt with
           | Some limit ->
             List.sort
               (List.filter (Hashtbl.keys pbuf) ~f:(fun t -> Int64.(t <= limit)))
               ~compare:Int64.compare
           | None -> [])
         else []
       in
       let bars =
         List.map ready_times ~f:(fun t ->
           let tbl = Hashtbl.find_and_remove pbuf t |> Option.value_exn in
           let row =
             List.sort
               (Hashtbl.to_alist tbl)
               ~compare:(fun (a, _) (b, _) -> String.compare a b)
           in
           let members =
             match Hashtbl.find_and_remove ubuf t with
             | Some m -> m
             | None -> String.Hash_set.create ()
           in
           t, row, members)
       in
       if fl
       then (
         Hashtbl.clear pbuf;
         Hashtbl.clear ubuf)
       else if wm_moved
       then
         Option.iter limit_opt ~f:(fun limit ->
           let stale =
             List.filter (Hashtbl.keys ubuf) ~f:(fun t -> Int64.(t <= limit))
           in
           List.iter stale ~f:(Hashtbl.remove ubuf));
       let wm = if wm_moved then limit_opt else None in
       { rows = bars; wm }))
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
      (p : panel_sig Incr.t)
      (u : universe_sig Incr.t)
      (how : string)
  : stream_sig Incr.t
  =
  let note_events, advance, _ = make_wm_tracker () in
  with_cutoff
    (Incr.map (across_bars ~flush p u) ~f:(fun sb ->
       let rows =
         List.map sb.rows ~f:(fun (t, row, members) ->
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
           { ts = t; value })
       in
       note_events rows;
       let wm = advance sb.wm in
       { rows; wm }))
;;

(* `across` with "rank", "demean" or "zscore": a panel with the rows of `p`,
   missing where the symbol is not in the group. A rank runs from 0 to 1,
   equal values share the mean of their places, and a group of one gets 0.5. *)
let across_panel
      ~(flush : bool Incr.t)
      (p : panel_sig Incr.t)
      (u : universe_sig Incr.t)
      (how : string)
  : panel_sig Incr.t
  =
  let advance_panel_wm = make_panel_wm_tracker () in
  with_cutoff
    (Incr.map (across_bars ~flush p u) ~f:(fun sb ->
       let rows =
         List.concat_map sb.rows ~f:(fun (t, row, members) ->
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
             , { ts = t; value = Option.value (Hashtbl.find result sym) ~default:Float.nan } )))
       in
       let wm = advance_panel_wm sb.wm in
       { rows; wm }))
;;
