(* The type checker.

   It walks the program once, top to bottom, keeping an environment of
   the names defined so far. For every expression it computes a type,
   and for streams that type includes the lag. A feature whose lag is
   above zero is rejected.

   A panel is one stream for each symbol. Every function that takes a
   stream takes a panel too and works on each symbol's stream by itself,
   so its rule is the stream's rule unchanged. Where two series meet, a
   stream beside a panel is paired with every symbol in turn, and the
   result is a panel. docs/17-many-stocks.md has the definitions and the
   argument.

   A universe says which symbols count at each time, and has a lag of
   its own. `present`, `top` and `ever` build one from a panel, and
   `across` is the one function that reads across symbols: it compares
   the members of a universe with one another at each bar. Its lag is
   the later of the panel's and the universe's, and a universe built
   from the whole sample is `future`, so a feature that leans on one is
   refused. docs/18-across.md has the argument.

   It knows arithmetic and the functions `shift`, `lead`, `rolling`,
   `bar`, `asof`, `zscore`, `fill`, `across`, `present`, `top` and
   `ever`.

   Every lag rule below is an upper bound. The arguments for them are in
   docs/06-lag-rules.md, docs/07-asof-and-grids.md,
   docs/08-zscore-and-causes.md, docs/14-fill.md and
   docs/16-enough-data.md.

   Alongside each lag the checker keeps its causes: the steps that
   raised it, each with a hint for undoing it. They change nothing about
   what is accepted. They are there so that a rejected feature can be
   told which operation to fix and how.

   An error is a position and a message. The first line of the message
   is a short title. A lag error then has indented lines under it: what
   was found, each cause, and a hint. docs/09-error-messages.md shows
   the format. *)

open Ast

exception Error of Loc.t * string

let fail loc fmt = Printf.ksprintf (fun msg -> raise (Error (loc, msg))) fmt

(* One step that raised a lag: the line that describes it, and what
   the reader could do about it. *)
type cause = { line : string; hint : string }

(* What the checker knows about an expression: its type, for a duration
   its value when that value is fixed at compile time, and for a stream
   the steps that raised its lag, earliest first. *)
type info = { ty : Types.t; known : int64 option; causes : cause list }

type entry = { info : info; defined_at : Loc.t }

module Env = Map.Make (String)

type env = entry Env.t

(* Words that choose a behaviour. They are written like names, but in
   these argument positions they are read as words and never looked up. *)
let aggregations = [ "sum"; "mean"; "std"; "min"; "max"; "first"; "last"; "count" ]
let window_modes = [ "trailing"; "centred" ]
let bar_stamps = [ "at_end"; "at_start" ]
let asof_directions = [ "backward"; "forward" ]
let zscore_modes = [ "expanding"; "full_sample" ]
let ewm_aggs = [ "mean"; "std" ]
let pair_aggs = [ "cov"; "corr"; "beta" ]
let across_modes = [ "rank"; "demean"; "zscore"; "mean"; "sum"; "count" ]

(* The across modes that give one number for the whole universe at each
   bar, and so a stream. The others give a number for each member. *)
let collapsing = [ "mean"; "sum"; "count" ]

(* "`a`, `b` or `c`" *)
let choices (words : string list) : string =
  match List.rev_map (fun w -> "`" ^ w ^ "`") words with
  | [] -> ""
  | [ only ] -> only
  | last :: rest -> String.concat ", " (List.rev rest) ^ " or " ^ last

let op_text : binop -> string = function Add -> "+" | Sub -> "-" | Mul -> "*" | Div -> "/"

(* --- arguments ---

   Each helper judges one argument that has already been checked, and
   either returns what the rule needs or reports the argument. *)

(* The three kinds of value that have a grid and a lag. *)
type shape = One | Each | Members

let shaped (shape : shape) (grid : Types.grid) (lag : Types.lag) : Types.t =
  match shape with
  | One -> Stream (grid, lag)
  | Each -> Panel (grid, lag)
  | Members -> Universe (grid, lag)

(* Two series met symbol by symbol. A stream stands beside every symbol
   of a panel, so anything with a panel is a panel. *)
let wider (a : shape) (b : shape) : shape =
  match (a, b) with One, One -> One | (One | Each | Members), _ -> Each

(* A stream or a panel: what every function of days 6 to 16 works on. *)
let series_arg ~fname ~position (a : expr) (i : info) : shape * Types.grid * Types.lag =
  match i.ty with
  | Stream (grid, lag) -> (One, grid, lag)
  | Panel (grid, lag) -> (Each, grid, lag)
  | Num | Duration | Universe _ ->
      fail a.loc "the %s argument of `%s` must be a stream or a panel, but this is a %s" position
        fname (Types.kind_name i.ty)

(* What `shift` and `lead` can move: a series, or a universe. *)
let movable_arg ~fname ~position (a : expr) (i : info) : shape * Types.grid * Types.lag =
  match i.ty with
  | Stream (grid, lag) -> (One, grid, lag)
  | Panel (grid, lag) -> (Each, grid, lag)
  | Universe (grid, lag) -> (Members, grid, lag)
  | Num | Duration ->
      fail a.loc "the %s argument of `%s` must be a stream, a panel or a universe, but this is a %s"
        position fname (Types.kind_name i.ty)

(* A duration whose value is fixed in the program text. The checker
   does arithmetic on it before any data exists, so a duration that
   arrives with the data cannot be used. *)
let duration_arg ~fname ~position ~what (a : expr) (i : info) : int64 =
  match (i.ty, i.known) with
  | (Num | Stream _ | Panel _ | Universe _), _ ->
      fail a.loc "the %s argument of `%s` must be a duration, but this is a %s" position fname
        (Types.kind_name i.ty)
  | Duration, None ->
      fail a.loc "the %s in `%s` must be known when the program is compiled, such as `5s`" what
        fname
  | Duration, Some d -> d

let positive ~fname ~what (a : expr) (d : int64) : unit =
  if Int64.compare d 0L <= 0 then fail a.loc "the %s in `%s` must be longer than zero" what fname

(* A bar grid has rows only at whole multiples of its width, and the
   type records the width and nothing else. So on a bar grid a shift has
   to move rows by whole bars, or they would land between grid points
   while the type still claimed the grid. Windows follow the same rule,
   so that a window always means a whole number of rows. *)
let whole_bars ~fname ~what (a : expr) (grid : Types.grid) (d : int64) : unit =
  match grid with
  | Event -> ()
  | Bar width ->
      if not (Int64.equal (Int64.rem d width) 0L) then
        fail a.loc "on grid `bar %s`, the %s in `%s` must be a whole number of bars, but %s is not"
          (Duration.to_string width) what fname (Duration.to_string d)

let word_arg ~fname ~position ~what (allowed : string list) (a : expr) : string =
  match a.v with
  | Var w when List.mem w allowed -> w
  | Var w -> fail a.loc "`%s` is not %s: use %s" w what (choices allowed)
  | Number _ | Duration _ | Neg _ | Binop _ | Call _ ->
      fail a.loc "the %s argument of `%s` must be %s: %s" position fname what (choices allowed)

(* A panel and nothing else: what is compared across symbols, and what
   a universe is built from. *)
let panel_arg ~fname ~position (a : expr) (i : info) : Types.grid * Types.lag =
  match i.ty with
  | Panel (grid, lag) -> (grid, lag)
  | Num | Duration | Stream _ | Universe _ ->
      fail a.loc "the %s argument of `%s` must be a panel, but this is a %s" position fname
        (Types.kind_name i.ty)

let universe_arg ~fname ~position (a : expr) (i : info) : Types.grid * Types.lag =
  match i.ty with
  | Universe (grid, lag) -> (grid, lag)
  | Num | Duration | Stream _ | Panel _ ->
      fail a.loc "the %s argument of `%s` must be a universe, but this is a %s" position fname
        (Types.kind_name i.ty)

(* A universe states its members bar by bar, so the panel it is built
   from has to be on a bar grid. *)
let bar_panel_arg ~fname (a : expr) (i : info) : Types.grid * Types.lag =
  let grid, lag = panel_arg ~fname ~position:"first" a i in
  match grid with
  | Bar _ -> (grid, lag)
  | Event ->
      fail a.loc "`%s` needs a panel on a bar grid, and this one is on the event grid: use `bar` first"
        fname

(* A count: a whole number written in the program, from 1 to 999999999.
   It is read as text, so a name bound to a number does not count, and
   neither does `10.0`. *)
let whole_count ~fname ~position ~what ~example (a : expr) : unit =
  let whole_and_in_range (text : string) : bool =
    let n = String.length text in
    let rec first i = if i < n && Char.equal text.[i] '0' then first (i + 1) else i in
    let digits = n - first 0 in
    (not (String.contains text '.')) && digits >= 1 && digits <= 9
  in
  let ok =
    match a.v with
    | Number text -> whole_and_in_range text
    | Var _ | Duration _ | Neg _ | Binop _ | Call _ -> false
  in
  if not ok then
    fail a.loc "the %s argument of `%s` must be %s: a whole number from 1 to 999999999, such as `%s`"
      position fname what example

(* The fewest values a window may hold. *)
let min_count_arg ~fname (a : expr) : unit =
  whole_count ~fname ~position:"fifth" ~what:"a minimum count" ~example:"10" a

(* --- causes ---

   One cause is one line: what was written, where, and what it did, as
   in "lead(..., 5s) at 3:9 adds +5s". The position is that of the
   function's name. *)

let cause_line (at : Loc.t) (what : string) (did : string) : string =
  Printf.sprintf "%s at %d:%d %s" what at.start.line at.start.col did

(* A step that moved a lag later by [amount]. A step that adds nothing
   is not a cause. Once a lag is `future`, a finite step explains
   nothing more, so it is not recorded either. *)
let raised (causes : cause list) ~(before : Types.lag) ~(amount : int64) (at : Loc.t)
    (what : string) ~(hint : string) : cause list =
  match before with
  | Future -> causes
  | Finite _ ->
      if Int64.compare amount 0L > 0 then
        let line = cause_line at what ("adds " ^ Types.lag_to_signed_string (Finite amount)) in
        causes @ [ { line; hint } ]
      else causes

(* Combining two streams keeps the causes of the later one, since that
   is the lag the result has. When the lags are equal both sets are
   kept, because fixing one side alone would not lower the result. *)
let later_causes (a_lag : Types.lag) (a : cause list) (b_lag : Types.lag) (b : cause list) :
    cause list =
  let order = Types.lag_compare a_lag b_lag in
  if order > 0 then a
  else if order < 0 then b
  else a @ List.filter (fun cause -> not (List.mem cause a)) b

(* Half of a window, rounded up, so an odd number of nanoseconds errs
   towards the later lag. *)
let half_up (w : int64) : int64 = Int64.add (Int64.div w 2L) (Int64.rem w 2L)

(* How far a centred window of width [window] reads ahead: half of it,
   and on a bar grid the last whole bar within that half. *)
let centred_reach (grid : Types.grid) (window : int64) : int64 =
  match grid with
  | Event -> half_up window
  | Bar width -> Int64.mul (Int64.div (Int64.div window width) 2L) width

let rec expr (env : env) (e : expr) : info =
  match e.v with
  | Number _ -> { ty = Num; known = None; causes = [] }
  | Duration d -> { ty = Duration; known = Some d; causes = [] }
  | Var x -> (
      match Env.find_opt x env with
      | Some entry -> entry.info
      | None -> fail e.loc "unknown name `%s`" x)
  | Neg a -> (
      let a_info = expr env a in
      match a_info.ty with
      | Num | Stream _ | Panel _ -> { a_info with known = None }
      | Duration -> fail a.loc "a Duration cannot be used in arithmetic"
      | Universe _ -> fail a.loc "a universe cannot be used in arithmetic")
  | Binop (op, l, r) -> arithmetic env e op l r
  | Call (f, args) -> (
      match f.v with
      | "shift" -> moved env e f args Types.lag_sub ~raises:false
      | "lead" -> moved env e f args Types.lag_add ~raises:true
      | "rolling" -> rolling env e f args
      | "paired" -> paired env e f args
      | "bar" -> bar env e f args
      | "asof" -> asof env e f args
      | "zscore" -> scaled "zscore" env e f args
      | "minmax" -> scaled "minmax" env e f args
      | "ewm" -> ewm env e args
      | "fill" -> fill env e args
      | "across" -> across env e args
      | "present" -> present env e args
      | "top" -> top env e args
      | "ever" -> ever env e f args
      | name ->
          fail f.loc
            "unknown function `%s`\n\
            \  hint  : the functions are `shift`, `lead`, `rolling`, `paired`, `bar`, `asof`, \
             `zscore`, `minmax`, `ewm`, `fill`, `across`, `present`, `top` and `ever`"
            name)

(* Arithmetic. A number is a constant, known at every time, so it never
   changes a lag. Two streams must be on the same grid, and the result is
   known only once both sides are, so it takes the later lag.

   With a panel on either side the same thing happens once for each
   symbol, and the result is a panel. A stream beside a panel is the
   same stream for every symbol. *)
and arithmetic (env : env) (e : expr) (op : binop) (l : expr) (r : expr) : info =
  let l_info = expr env l in
  let r_info = expr env r in
  let ty, causes =
    match (l_info.ty, r_info.ty) with
    | Duration, _ -> fail l.loc "a Duration cannot be used in arithmetic"
    | _, Duration -> fail r.loc "a Duration cannot be used in arithmetic"
    | Universe _, _ -> fail l.loc "a universe cannot be used in arithmetic"
    | _, Universe _ -> fail r.loc "a universe cannot be used in arithmetic"
    | Num, Num -> (Types.Num, [])
    | (Stream _ | Panel _), Num -> (l_info.ty, l_info.causes)
    | Num, (Stream _ | Panel _) -> (r_info.ty, r_info.causes)
    | (Stream _ | Panel _), (Stream _ | Panel _) ->
        let l_shape, l_grid, l_lag = series_arg ~fname:(op_text op) ~position:"left" l l_info in
        let r_shape, r_grid, r_lag = series_arg ~fname:(op_text op) ~position:"right" r r_info in
        if not (Types.grid_equal l_grid r_grid) then
          fail e.loc
            "the two sides of `%s` are on different grids, `%s` and `%s`: bring them to one \
             grid with `bar` or `asof` first"
            (op_text op) (Types.grid_to_string l_grid) (Types.grid_to_string r_grid)
        else
          ( shaped (wider l_shape r_shape) l_grid (Types.lag_max l_lag r_lag),
            later_causes l_lag l_info.causes r_lag r_info.causes )
  in
  { ty; known = None; causes }

(* shift(s, d): the row of s at time u is moved to u + d, so the value
   at t is s at t - d. That row was known by (t - d) + L, which is
   t + (L - d): the lag goes down by d.

   lead(s, d): the row of s at time u is moved to u - d, so the value at
   t is s at t + d. That row is known by (t + d) + L: the lag goes up
   by d.

   A panel is moved one symbol at a time, which is the same statement
   once for each symbol. A universe is moved the same way: the members
   listed at time u become the members at u + d or u - d, and what was
   known by u + L is known by the same clock time as before. *)
and moved (env : env) (e : expr) (f : string located) (args : expr list)
    (apply : Types.lag -> int64 -> Types.lag) ~(raises : bool) : info =
  let fname = f.v in
  match args with
  | [ s; d ] ->
      (* Arguments are checked left to right, so the first problem in
         reading order is the one reported. *)
      let s_info = expr env s in
      let d_info = expr env d in
      let shape, grid, lag = movable_arg ~fname ~position:"first" s s_info in
      let amount = duration_arg ~fname ~position:"second" ~what:"amount" d d_info in
      whole_bars ~fname ~what:"amount" d grid amount;
      let causes =
        if raises then
          raised s_info.causes ~before:lag ~amount f.loc
            (Printf.sprintf "%s(..., %s)" fname (Duration.to_string amount))
            ~hint:
              (Printf.sprintf "shift the result back by %s, or make this a `label`"
                 (Duration.to_string amount))
        else s_info.causes
      in
      { ty = shaped shape grid (apply lag amount); known = None; causes }
  | _ ->
      fail e.loc "`%s` takes 2 arguments (a stream and a duration), but got %d" fname
        (List.length args)

(* rolling(s, w, trailing, f): the window at t covers (t - w, t]. Its
   latest row is at t or before, so the lag is unchanged.

   rolling(s, w, centred, f): the window at t covers t - w/2 to t + w/2.
   Its latest row can be at t + w/2, known by t + w/2 + L: the lag goes
   up by half the window.

   On a bar grid the rows sit a whole number of bars apart, so the
   latest row in a centred window is the last whole bar at or before
   t + w/2. A window of three bars reaches one bar ahead, not one and a
   half.

   rolling(s, w, mode, f, n): the same window, and the result is missing
   unless the window holds at least n values. Whether it does is decided
   by the rows in the window and by nothing else, so the lag is the one
   the window already had. *)
and rolling (env : env) (e : expr) (f : string located) (args : expr list) : info =
  let fname = "rolling" in
  match args with
  | s :: w :: mode :: how :: least when List.compare_length_with least 1 <= 0 ->
      let s_info = expr env s in
      let w_info = expr env w in
      let shape, grid, lag = series_arg ~fname ~position:"first" s s_info in
      let window = duration_arg ~fname ~position:"second" ~what:"window" w w_info in
      positive ~fname ~what:"window" w window;
      whole_bars ~fname ~what:"window" w grid window;
      let mode = word_arg ~fname ~position:"third" ~what:"a window mode" window_modes mode in
      let (_ : string) =
        word_arg ~fname ~position:"fourth" ~what:"an aggregation" aggregations how
      in
      List.iter (min_count_arg ~fname) least;
      let reach = centred_reach grid window in
      let centred = String.equal mode "centred" in
      let causes =
        if centred then
          raised s_info.causes ~before:lag ~amount:reach f.loc
            (Printf.sprintf "rolling(..., %s, centred, ...)" (Duration.to_string window))
            ~hint:
              (Printf.sprintf "use `trailing`, or shift the input back by %s"
                 (Duration.to_string reach))
        else s_info.causes
      in
      let lag = if centred then Types.lag_add lag reach else lag in
      { ty = shaped shape grid lag; known = None; causes }
  | _ ->
      fail e.loc
        "`rolling` takes 4 or 5 arguments (a stream, a window, a window mode, an aggregation \
         and an optional minimum count), but got %d"
        (List.length args)

(* paired(a, b, w, mode, how, n): the covariance, correlation or beta
   of two series over a window, counting the timestamps at which both
   have a value. Its rows are those of a + b, and as for a + b the two
   must be on one grid and the result is known once both sides are: the
   later of the two lags. A centred window then adds half of itself, as
   it does for `rolling`. *)
and paired (env : env) (e : expr) (f : string located) (args : expr list) : info =
  let fname = "paired" in
  match args with
  | l :: r :: span :: mode :: how :: count when List.compare_length_with count 1 <= 0 ->
      let l_info = expr env l in
      let r_info = expr env r in
      let span_info = expr env span in
      let l_shape, grid, l_lag = series_arg ~fname ~position:"first" l l_info in
      let r_shape, r_grid, r_lag = series_arg ~fname ~position:"second" r r_info in
      if not (Types.grid_equal grid r_grid) then
        fail e.loc
          "the two series of `paired` are on different grids, `%s` and `%s`: bring them to one \
           grid with `bar` or `asof` first"
          (Types.grid_to_string grid) (Types.grid_to_string r_grid);
      let window = duration_arg ~fname ~position:"third" ~what:"window" span span_info in
      positive ~fname ~what:"window" span window;
      whole_bars ~fname ~what:"window" span grid window;
      let mode = word_arg ~fname ~position:"fourth" ~what:"a window mode" window_modes mode in
      let (_ : string) =
        word_arg ~fname ~position:"fifth" ~what:"a pair aggregation" pair_aggs how
      in
      List.iter
        (whole_count ~fname ~position:"sixth" ~what:"a minimum count" ~example:"10")
        count;
      let lag = Types.lag_max l_lag r_lag in
      let causes = later_causes l_lag l_info.causes r_lag r_info.causes in
      let shape = wider l_shape r_shape in
      if String.equal "centred" mode then
        let reach = centred_reach grid window in
        let causes =
          raised causes ~before:lag ~amount:reach f.loc
            (Printf.sprintf "paired(..., %s, centred, ...)" (Duration.to_string window))
            ~hint:
              (Printf.sprintf "use `trailing`, or shift the inputs back by %s"
                 (Duration.to_string reach))
        in
        { ty = shaped shape grid (Types.lag_add lag reach); known = None; causes }
      else { ty = shaped shape grid lag; known = None; causes }
  | _ ->
      fail e.loc
        "`paired` takes 5 or 6 arguments (two streams, a window, a window mode, a pair \
         aggregation and an optional minimum count), but got %d"
        (List.length args)

(* bar(s, d, f): one row every d, stamped with the end of its bar. The
   bar stamped t covers (t - d, t], so its latest row is at t or before
   and the lag is unchanged.

   bar(s, d, f, at_start): the same bar stamped with its start. The bar
   stamped t covers (t, t + d], so its latest row can be at t + d, known
   by t + d + L: the lag goes up by d. *)
and bar (env : env) (e : expr) (f : string located) (args : expr list) : info =
  let fname = "bar" in
  match args with
  | s :: d :: how :: stamp when List.compare_length_with stamp 1 <= 0 ->
      let s_info = expr env s in
      let d_info = expr env d in
      let shape, grid, lag = series_arg ~fname ~position:"first" s s_info in
      let width = duration_arg ~fname ~position:"second" ~what:"width" d d_info in
      positive ~fname ~what:"width" d width;
      (match grid with
      | Event -> ()
      | Bar old ->
          (* [old] is above zero: every bar grid in the environment came
             from a declaration or from this function, and both check it. *)
          if not (Int64.equal (Int64.rem width old) 0L) then
            fail d.loc
              "rows on grid `bar %s` cannot be grouped into bars of %s: the new width must be a \
               whole number of the old bars"
              (Duration.to_string old) (Duration.to_string width));
      let (_ : string) =
        word_arg ~fname ~position:"third" ~what:"an aggregation" aggregations how
      in
      let at_start =
        match stamp with
        | [] -> false
        | st :: _ ->
            String.equal
              (word_arg ~fname ~position:"fourth" ~what:"a bar stamp" bar_stamps st)
              "at_start"
      in
      let causes =
        if at_start then
          raised s_info.causes ~before:lag ~amount:width f.loc
            (Printf.sprintf "bar(..., %s, ..., at_start)" (Duration.to_string width))
            ~hint:"stamp bars at their end time, which is the default here"
        else s_info.causes
      in
      let lag = if at_start then Types.lag_add lag width else lag in
      { ty = shaped shape (Bar width) lag; known = None; causes }
  | _ ->
      fail e.loc
        "`bar` takes 3 or 4 arguments (a stream, a width, an aggregation and an optional bar \
         stamp), but got %d"
        (List.length args)

(* asof(a, b): for each row of a, the latest row of b at or before it.
   The result has the rows of a and the values of b. The row of b it
   reads is at t or before, known by t + Lb. Which rows exist is decided
   by a, known by t + La. So the lag is the later of the two.

   asof(a, b, forward): the next row of b at or after each row of a.
   There is no limit on how far ahead that row is, so no finite lag is
   true and the result is `future`. *)
and asof (env : env) (e : expr) (f : string located) (args : expr list) : info =
  let fname = "asof" in
  match args with
  | a :: b :: direction when List.compare_length_with direction 1 <= 0 ->
      let a_info = expr env a in
      let b_info = expr env b in
      let a_shape, grid, a_lag = series_arg ~fname ~position:"first" a a_info in
      let b_shape, _, b_lag = series_arg ~fname ~position:"second" b b_info in
      let forward =
        match direction with
        | [] -> false
        | word :: _ ->
            String.equal
              (word_arg ~fname ~position:"third" ~what:"a direction" asof_directions word)
              "forward"
      in
      let lag = if forward then Types.Future else Types.lag_max a_lag b_lag in
      let causes = later_causes a_lag a_info.causes b_lag b_info.causes in
      let causes =
        if forward then
          causes
          @ [
              {
                line =
                  cause_line f.loc "asof(..., forward)" "reads the next row, however far ahead";
                hint = "use `backward`, which is the default here";
              };
            ]
        else causes
      in
      { ty = shaped (wider a_shape b_shape) grid lag; known = None; causes }
  | _ ->
      fail e.loc
        "`asof` takes 2 or 3 arguments (two streams and an optional direction), but got %d"
        (List.length args)

(* zscore(s, expanding): each value is standardised with the mean and
   spread of the rows up to its own time. The latest row it reads is at
   t, so the lag is unchanged.

   zscore(s, full_sample): the mean and spread come from every row of
   the sample, including all the later ones. No finite lag is true, so
   the result is `future`.

   minmax(s, expanding) and minmax(s, full_sample) are the same with the
   smallest and largest value in place of the mean and spread: where
   each value sits between them, from 0 to 1. The smallest and largest
   so far are read from rows up to t. The smallest and largest of the
   whole sample are not known until the sample ends. *)
and scaled (fname : string) (env : env) (e : expr) (f : string located) (args : expr list) : info =
  match args with
  | [ s; mode ] ->
      let s_info = expr env s in
      let shape, grid, lag = series_arg ~fname ~position:"first" s s_info in
      let mode =
        word_arg ~fname ~position:"second" ~what:(Printf.sprintf "a %s mode" fname) zscore_modes mode
      in
      if String.equal mode "full_sample" then
        {
          ty = shaped shape grid Types.Future;
          known = None;
          causes =
            s_info.causes
            @ [
                {
                  line = cause_line f.loc (fname ^ "(..., full_sample)") "uses the whole sample";
                  hint = "use `expanding`";
                };
              ];
        }
      else { ty = shaped shape grid lag; known = None; causes = s_info.causes }
  | _ ->
      fail e.loc "`%s` takes 2 arguments (a stream and a %s mode), but got %d" fname fname
        (List.length args)

(* ewm(s, halflife, how): exponentially weighted mean or standard
   deviation over the rows at or before each timestamp, with weights
   decaying by half every `halflife`. Only past and present rows are
   read, so the grid, lag and causes are unchanged. *)
and ewm (env : env) (e : expr) (args : expr list) : info =
  let fname = "ewm" in
  match args with
  | [ s; h; how ] ->
      let s_info = expr env s in
      let h_info = expr env h in
      let shape, grid, lag = series_arg ~fname ~position:"first" s s_info in
      let halflife = duration_arg ~fname ~position:"second" ~what:"halflife" h h_info in
      positive ~fname ~what:"halflife" h halflife;
      let (_ : string) =
        word_arg ~fname ~position:"third" ~what:"an ewm aggregation" ewm_aggs how
      in
      { ty = shaped shape grid lag; known = None; causes = s_info.causes }
  | _ ->
      fail e.loc
        "`ewm` takes 3 arguments (a stream, a halflife and an ewm aggregation), but got %d"
        (List.length args)

(* fill(s, x): the stream s with every missing value replaced by the
   number x. The value at a row is either the one s had there or a
   constant, and whether s is missing at a row is known exactly when its
   value there is. So the lag is unchanged, and so are the causes. No
   row is added: a time at which s has no row has none in the result.

   fill(s, b): the same with a second stream in place of the number. A
   missing value of s is replaced by the value b has at that timestamp,
   and stays missing if b has no row there or is missing too. The value
   at a row is the one s had or the one b had, so it is known once both
   are: the later of the two lags, as for a sum. The two must be on one
   grid, as for a sum. *)
and fill (env : env) (e : expr) (args : expr list) : info =
  let fname = "fill" in
  match args with
  | [ s; x ] -> (
      let s_info = expr env s in
      let shape, grid, lag = series_arg ~fname ~position:"first" s s_info in
      let x_info = expr env x in
      match x_info.ty with
      | Num -> { ty = shaped shape grid lag; known = None; causes = s_info.causes }
      | Stream _ | Panel _ ->
          let x_shape, x_grid, x_lag = series_arg ~fname ~position:"second" x x_info in
          if not (Types.grid_equal grid x_grid) then
            fail e.loc
              "the two arguments of `fill` are on different grids, `%s` and `%s`: bring them to \
               one grid with `bar` or `asof` first"
              (Types.grid_to_string grid) (Types.grid_to_string x_grid)
          else
            {
              ty = shaped (wider shape x_shape) grid (Types.lag_max lag x_lag);
              known = None;
              causes = later_causes lag s_info.causes x_lag x_info.causes;
            }
      | Duration | Universe _ ->
          fail x.loc
            "the second argument of `fill` must be a number, a stream or a panel, but this is a %s"
            (Types.kind_name x_info.ty))
  | _ ->
      fail e.loc "`fill` takes 2 arguments (a stream, and a number or a stream), but got %d"
        (List.length args)

(* across(p, u, how): at each bar, the symbols that u lists at that bar
   are compared with one another on the values p has for them there.
   `rank`, `demean` and `zscore` give each member a number, so the
   result is a panel. `mean`, `sum` and `count` give one number for the
   bar, so the result is a stream.

   A member's value at t is made from the values of all the members at
   t, known by t + Lp, and from who the members are at t, known by
   t + Lu. So the lag is the later of the two. This is the one place
   where a value depends on other symbols, and the universe's lag is how
   the choice of those symbols is accounted for. *)
and across (env : env) (e : expr) (args : expr list) : info =
  let fname = "across" in
  match args with
  | [ p; u; how ] ->
      let p_info = expr env p in
      let u_info = expr env u in
      let grid, p_lag = panel_arg ~fname ~position:"first" p p_info in
      let u_grid, u_lag = universe_arg ~fname ~position:"second" u u_info in
      if not (Types.grid_equal grid u_grid) then
        fail e.loc
          "the panel and the universe in `across` are on different grids, `%s` and `%s`: bring \
           the panel to the universe's grid with `bar` first"
          (Types.grid_to_string grid) (Types.grid_to_string u_grid);
      let how = word_arg ~fname ~position:"third" ~what:"an across mode" across_modes how in
      let shape = if List.mem how collapsing then One else Each in
      {
        ty = shaped shape grid (Types.lag_max p_lag u_lag);
        known = None;
        causes = later_causes p_lag p_info.causes u_lag u_info.causes;
      }
  | _ ->
      fail e.loc
        "`across` takes 3 arguments (a panel, a universe and an across mode), but got %d"
        (List.length args)

(* present(p): at each bar, the symbols for which p has a value there.
   Who they are is decided by the rows of p at t, so the universe is
   known when p is: the lag of p. *)
and present (env : env) (e : expr) (args : expr list) : info =
  let fname = "present" in
  match args with
  | [ p ] ->
      let p_info = expr env p in
      let grid, lag = bar_panel_arg ~fname p p_info in
      { ty = Universe (grid, lag); known = None; causes = p_info.causes }
  | _ -> fail e.loc "`present` takes 1 argument (a panel), but got %d" (List.length args)

(* top(p, n): at each bar, the n symbols with the largest values of p
   there. Decided by the rows of p at t, like `present`: the lag of p. *)
and top (env : env) (e : expr) (args : expr list) : info =
  let fname = "top" in
  match args with
  | [ p; n ] ->
      let p_info = expr env p in
      let grid, lag = bar_panel_arg ~fname p p_info in
      whole_count ~fname ~position:"second" ~what:"a count of symbols" ~example:"100" n;
      { ty = Universe (grid, lag); known = None; causes = p_info.causes }
  | _ ->
      fail e.loc "`top` takes 2 arguments (a panel and a count of symbols), but got %d"
        (List.length args)

(* ever(p): the symbols for which p has a value at any time in the
   sample, the same set at every bar. Whether a symbol is in it can turn
   on a row at the very end, so no finite lag is true: `future`. This is
   the universe a file of survivors amounts to, written down. *)
and ever (env : env) (e : expr) (f : string located) (args : expr list) : info =
  let fname = "ever" in
  match args with
  | [ p ] ->
      let p_info = expr env p in
      let grid, _ = bar_panel_arg ~fname p p_info in
      {
        ty = Universe (grid, Types.Future);
        known = None;
        causes =
          p_info.causes
          @ [
              {
                line = cause_line f.loc "ever(...)" "uses the whole sample";
                hint = "use `present`, which lists the symbols that have a value at each bar";
              };
            ];
      }
  | _ -> fail e.loc "`ever` takes 1 argument (a panel), but got %d" (List.length args)

(* A type as written in the program. A bar grid needs a real width. A
   universe needs a bar grid: membership is stated bar by bar, and there
   is no shared moment on an event grid at which to state it. *)
let declared_type (t : ty located) : Types.t =
  match t.v with
  | (TStream (Bar width, _) | TPanel (Bar width, _) | TUniverse (Bar width, _))
    when Int64.compare width 0L <= 0 ->
      fail t.loc "a bar grid needs a width longer than zero"
  | TUniverse (Event, _) -> fail t.loc "a universe needs a bar grid, such as `bar 1min`"
  | TNum | TDuration | TStream _ | TPanel _ | TUniverse _ -> Types.of_ast t.v

(* The causes of a lag, as lines under an error message, each followed
   by its hint when [hints] is set. *)
let cause_lines ~(hints : bool) (causes : cause list) : string =
  String.concat ""
    (List.map
       (fun cause ->
         "\n  cause : " ^ cause.line ^ if hints then "\n  hint  : " ^ cause.hint else "")
       causes)

(* A declaration that states a lag. It is a cause when it sets the lag
   above what the program accounts for, since nothing else then explains
   the delay. *)
let declared_cause (name : string located) (what : string) (lag : Types.lag) ~(hint : string) :
    cause =
  { line = cause_line name.loc what ("is declared with lag " ^ Types.lag_to_signed_string lag); hint }

(* A type annotation is a claim the checker verifies. It may state a
   later lag than the one computed, which is a weaker claim and safe. It
   may never state an earlier one: that would let a program relabel a
   value from the future as available now. *)
let annotate (name : string located) (annotation : ty located) (value : info) : info =
  let declared = declared_type annotation in
  match (declared, value.ty) with
  | Num, Num | Duration, Duration -> value
  | Stream (declared_grid, declared_lag), Stream (grid, lag)
  | Panel (declared_grid, declared_lag), Panel (grid, lag)
  | Universe (declared_grid, declared_lag), Universe (grid, lag) ->
      if not (Types.grid_equal declared_grid grid) then
        fail annotation.loc "`%s` is declared on grid `%s`, but its value is on grid `%s`"
          name.v
          (Types.grid_to_string declared_grid)
          (Types.grid_to_string grid)
      else if not (Types.lag_le lag declared_lag) then
        let hint =
          match lag with
          | Finite _ ->
              Printf.sprintf "declare `%s` with lag %s or later, or leave the annotation off"
                name.v (Types.lag_to_string lag)
          | Future -> "leave the annotation off: a declared lag cannot be `future`"
        in
        fail annotation.loc
          "an annotation cannot lower a lag\n\
          \  `%s` is declared with lag %s, but its value has lag %s%s\n\
          \  hint  : %s"
          name.v
          (Types.lag_to_signed_string declared_lag)
          (Types.lag_to_signed_string lag)
          (cause_lines ~hints:false value.causes)
          hint
      else
        let causes =
          if Types.lag_equal lag declared_lag then value.causes
          else
            value.causes
            @ [
                declared_cause name ("`" ^ name.v ^ "`") declared_lag
                  ~hint:
                    (Printf.sprintf
                       "the value has lag %s, so declare that or leave the annotation off"
                       (Types.lag_to_string lag));
              ]
        in
        { ty = declared; known = None; causes }
  | (Num | Duration | Stream _ | Panel _ | Universe _), _ ->
      fail annotation.loc "`%s` is declared as a %s, but its value is a %s" name.v
        (Types.kind_name declared) (Types.kind_name value.ty)

let require_fresh (env : env) (name : string located) : unit =
  match Env.find_opt name.v env with
  | None -> ()
  | Some entry ->
      fail name.loc "`%s` is already defined at %d:%d" name.v entry.defined_at.start.line
        entry.defined_at.start.col

let define (env : env) (name : string located) (info : info) : env =
  Env.add name.v { info; defined_at = name.loc } env

(* A feature or label must be a stream or a panel. For a feature, the lag
   must also be zero or less. A label is a prediction target and may look
   ahead. A universe is not an output: it says who is counted, and it is
   used by being handed to a function. *)
let output (what : string) ~(must_be_safe : bool) (name : string located) (body : expr)
    (value : info) : unit =
  match value.ty with
  | Num | Duration | Universe _ ->
      fail body.loc "a %s must be a stream or a panel, but this is a %s" what
        (Types.kind_name value.ty)
  | Stream (_, lag) | Panel (_, lag) ->
      if must_be_safe && not (Types.lag_is_safe lag) then
        fail body.loc
          "feature reads the future\n\
          \  feature `%s` has lag %s, and a feature needs a lag of zero or less%s"
          name.v
          (Types.lag_to_signed_string lag)
          (cause_lines ~hints:true value.causes)

let decl (env : env) (d : decl) : env * Types.t =
  match d.v with
  | Input (name, t) ->
      require_fresh env name;
      let ty = declared_type t in
      let causes =
        match ty with
        | (Stream (grid, lag) | Panel (grid, lag) | Universe (grid, lag))
          when not (Types.lag_is_safe lag) ->
            let amount = Types.lag_to_string lag in
            let hint =
              match grid with
              | Event -> Printf.sprintf "shift `%s` back by %s or more" name.v amount
              | Bar width ->
                  Printf.sprintf "shift `%s` back by %s or more, in whole bars of %s" name.v
                    amount (Duration.to_string width)
            in
            [ declared_cause name ("input `" ^ name.v ^ "`") lag ~hint ]
        | Num | Duration | Stream _ | Panel _ | Universe _ -> []
      in
      let info = { ty; known = None; causes } in
      (define env name info, info.ty)
  | Let (name, annotation, body) ->
      require_fresh env name;
      let value = expr env body in
      let info =
        match annotation with None -> value | Some a -> annotate name a value
      in
      (define env name info, info.ty)
  | Feature (name, body) ->
      require_fresh env name;
      let value = expr env body in
      output "feature" ~must_be_safe:true name body value;
      (define env name value, value.ty)
  | Label (name, body) ->
      require_fresh env name;
      let value = expr env body in
      output "label" ~must_be_safe:false name body value;
      (define env name value, value.ty)

(* Check a whole program. On success, every declaration is paired with
   the type the checker gave it. *)
let program (p : program) : ((Ast.decl * Types.t) list, Loc.t * string) result =
  let step (env, done_) d =
    let env, ty = decl env d in
    (env, (d, ty) :: done_)
  in
  match List.fold_left step (Env.empty, []) p with
  | _, checked -> Ok (List.rev checked)
  | exception Error (l, msg) -> Error (l, msg)

let keyword_of (d : decl) : string =
  match d.v with Input _ -> "input" | Let _ -> "let" | Feature _ -> "feature" | Label _ -> "label"

let name_of (d : decl) : string =
  match d.v with
  | Input (name, _) | Let (name, _, _) | Feature (name, _) | Label (name, _) -> name.v

(* One line per declaration: "let x : Stream[event, lag -1s]". *)
let report (checked : (Ast.decl * Types.t) list) : string =
  String.concat ""
    (List.map
       (fun (d, ty) ->
         Printf.sprintf "%s %s : %s\n" (keyword_of d) (name_of d) (Types.to_string ty))
       checked)
