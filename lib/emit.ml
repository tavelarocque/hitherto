(* The code generator: a checked program becomes Python with pandas.

   Lags and grids are gone from the output. They existed to decide
   whether the program is allowed, and by this point it is. What remains
   is one Python function that takes a pandas Series for each input and
   returns the features and the labels.

   The generator must only be given a program the checker accepted. It
   relies on that: it does not check kinds, arities or mode words again.

   Each operation is emitted so that it reads no row later than the
   checker's rule assumed. That is the link between the proofs in docs/
   and the code that runs, and scripts/diff_emit.py tests it.

   Arithmetic, `shift`, `lead`, `rolling` and `fill` are written as pandas
   calls directly. `bar`, `asof` and `zscore` are calls into the small
   runtime module, runtime/hto_rt.py, where each is a few lines of pandas written
   and tested once.

   Many stocks. A panel is a Python dict from symbol to Series, and a
   universe a dict from symbol to the bars at which it is a member. A
   function of one stream is emitted for a panel as the same pandas
   inside `hto_rt.each(panel, lambda s_: ...)`, and a function of two
   series as `hto_rt.pair(a, b, lambda a_, b_: ...)`. So the pandas a
   symbol gets is the pandas a stream gets, character for character.
   `bar` on a panel, `across` and the functions that build a universe
   are calls into the runtime module, since each has a definition of
   its own. The generator therefore has to know which expressions are
   panels, and it works that out again from the checked types of the
   names. *)

open Ast

(* Reaching this means the program was not type checked first. *)
let unchecked what = invalid_arg ("Emit: " ^ what ^ ", which the checker rejects")

module Env = Map.Make (String)

(* --- names ---

   A name in the source becomes the same name in Python, unless Python
   or the generated code already uses that word. Then it gets a trailing
   underscore. A name that already ends in an underscore gets one more,
   so two different source names can never become the same Python name. *)

let python_words =
  [
    "False"; "None"; "True"; "and"; "as"; "assert"; "async"; "await"; "break"; "class";
    "continue"; "def"; "del"; "elif"; "else"; "except"; "finally"; "for"; "from"; "global";
    "if"; "import"; "in"; "is"; "lambda"; "nonlocal"; "not"; "or"; "pass"; "raise"; "return";
    "try"; "while"; "with"; "yield"; "match"; "case"; "type";
  ]

let generated_words = [ "pd"; "hto_rt"; "run" ]

(* The generated name for the end of the sample. Like the lambdas' names
   below, it ends in one underscore, and `end` is in neither list above,
   so no name from the source becomes it. *)
let end_ = "end_"

(* The names the generated lambdas bind. `py_name` never produces a name
   that ends in exactly one underscore unless the name without it is in
   one of the two lists above, and `s`, `a` and `b` are in neither. So no
   name from the source can be captured by one of these. *)
let one_ = "s_"
let left_ = "a_"
let right_ = "b_"

let py_name (x : string) : string =
  let ends_in_underscore = String.length x > 0 && Char.equal x.[String.length x - 1] '_' in
  if List.mem x python_words || List.mem x generated_words || ends_in_underscore then x ^ "_"
  else x

(* --- literals --- *)

(* A whole number keeps its digits but loses leading zeros, which Python
   does not allow. A number with a decimal point is valid Python as it is. *)
let number (text : string) : string =
  if String.contains text '.' then text
  else
    let n = String.length text in
    let rec first i = if i < n - 1 && Char.equal text.[i] '0' then first (i + 1) else i in
    let start = first 0 in
    String.sub text start (n - start)

let timedelta (ns : int64) : string = Printf.sprintf "pd.Timedelta(\"%s\")" (Duration.to_string ns)

(* A duration argument is a literal or a name bound to one. [known]
   holds the names. *)
let duration_value (known : int64 Env.t) (e : expr) : int64 =
  match e.v with
  | Duration d -> d
  | Var x -> ( match Env.find_opt x known with Some d -> d | None -> unchecked "an unknown duration")
  | Number _ | Neg _ | Binop _ | Call _ -> unchecked "a duration that is not a literal or a name"

let word (e : expr) : string =
  match e.v with
  | Var w -> w
  | Number _ | Duration _ | Neg _ | Binop _ | Call _ -> unchecked "a mode that is not a word"

(* --- kinds ---

   What an expression is, as far as the generator needs to know: a
   number, one stream, a stream for each symbol, or a universe. The
   checker has already settled that the program is well formed, so this
   only has to follow the same rules without checking them. *)

type kind = KNum | KStream | KPanel | KUniverse

(* --- how far a series can reach ---

   Bars for a symbol of a panel run to a fixed moment and not to the
   symbol's own last row. That moment must not depend on any row of the
   panel, or the panel's future would show in which bars exist. So it is
   worked out here, at compile time, as a formula in one unknown: the end
   of the sample, which is the last row of any input.

   An input reaches the end of the sample. A shift moves that later and a
   lead earlier. A bar rounds it up to the end of the bar it falls in.
   Two series together reach as far as the later of the two. A bound is a
   list of such formulas, and the series reaches the latest of them. *)

type reach =
  | Sample (* the end of the sample *)
  | Moved of reach * int64 (* that much later; negative for earlier *)
  | Barred of reach * int64 * bool (* the stamp of the bar of that width; true for at_start *)

type bound = reach list

let moved (by : int64) (b : bound) : bound =
  List.map
    (function
      | Moved (r, d) ->
          let total = Int64.add d by in
          if Int64.equal total 0L then r else Moved (r, total)
      | (Sample | Barred _) as r -> if Int64.equal by 0L then r else Moved (r, by))
    b

let latest (a : bound) (b : bound) : bound = List.sort_uniq compare (a @ b)

type env = {
  known : int64 Env.t; (* names bound to a duration fixed in the program *)
  kinds : kind Env.t; (* every other name *)
  bounds : bound Env.t; (* how far each stream and panel can reach *)
  from_panel : bool Env.t; (* whether a name's rows come, in part, from a panel *)
}

let kind_of_type : Types.t -> kind option = function
  | Num -> Some KNum
  | Duration -> None
  | Stream _ -> Some KStream
  | Panel _ -> Some KPanel
  | Universe _ -> Some KUniverse

(* Two series together: a panel if either is one. *)
let wider (a : kind) (b : kind) : kind =
  match (a, b) with
  | KPanel, _ | _, KPanel -> KPanel
  | KStream, _ | _, KStream -> KStream
  | KUniverse, _ | _, KUniverse -> unchecked "a universe used as a series"
  | KNum, KNum -> KNum

let collapsing = [ "mean"; "sum"; "count" ]

let rec kind_of (env : env) (e : expr) : kind =
  match e.v with
  | Number _ -> KNum
  | Duration _ -> unchecked "a duration used as a value"
  | Var x -> (
      match Env.find_opt x env.kinds with Some k -> k | None -> unchecked "an unknown name")
  | Neg a -> kind_of env a
  | Binop (_, a, b) -> wider (kind_of env a) (kind_of env b)
  | Call (f, args) -> (
      match (f.v, args) with
      | ("shift" | "lead" | "rolling" | "bar" | "zscore" | "minmax" | "ewm"), s :: _ -> kind_of env s
      | ("asof" | "fill"), a :: b :: _ -> wider (kind_of env a) (kind_of env b)
      | "paired", l :: r :: _ -> wider (kind_of env l) (kind_of env r)
      | "across", [ _; _; how ] -> if List.mem (word how) collapsing then KStream else KPanel
      | ("present" | "top" | "ever"), _ -> KUniverse
      | _, _ -> unchecked ("a call to `" ^ f.v ^ "` in this form"))

(* How far the rows of an expression can reach. A number has no rows,
   and neither has a universe as far as this goes: its bound is empty. *)
let rec bound_of (env : env) (e : expr) : bound =
  match e.v with
  | Number _ | Duration _ -> []
  | Var x -> ( match Env.find_opt x env.bounds with Some b -> b | None -> [])
  | Neg a -> bound_of env a
  | Binop (_, a, b) -> latest (bound_of env a) (bound_of env b)
  | Call (f, args) -> (
      match (f.v, args) with
      | "shift", [ s; d ] -> moved (duration_value env.known d) (bound_of env s)
      | "lead", [ s; d ] -> moved (Int64.neg (duration_value env.known d)) (bound_of env s)
      | ("rolling" | "zscore" | "minmax" | "ewm"), s :: _ -> bound_of env s
      (* The rows of a + b, so as far as either reaches. *)
      | "paired", a :: b :: _ -> latest (bound_of env a) (bound_of env b)
      | "bar", s :: d :: _ :: stamp ->
          let at_start = match stamp with [ st ] -> String.equal (word st) "at_start" | _ -> false in
          let width = duration_value env.known d in
          List.map (fun r -> Barred (r, width, at_start)) (bound_of env s)
      (* The result has the rows of the first series, so it reaches as far
         as that one does. *)
      | ("asof" | "fill"), a :: _ :: _ -> bound_of env a
      | "across", p :: _ -> bound_of env p
      | _, _ -> [])

(* Whether any row of an expression comes from a panel. A panel does, and
   so does a stream made from one by `across`, and anything built on
   either. Where such a series stops is decided by where the panel's rows
   stop, which is the panel's own future. So its bars must run to its
   bound as a panel's do, and not to its own last row as the bars of a
   plain stream do. *)
let rec from_panel (env : env) (e : expr) : bool =
  match e.v with
  | Number _ | Duration _ -> false
  | Var x -> ( match Env.find_opt x env.from_panel with Some b -> b | None -> false)
  | Neg a -> from_panel env a
  | Binop (_, a, b) -> from_panel env a || from_panel env b
  | Call (f, args) -> (
      match (f.v, args) with
      | ("shift" | "lead" | "rolling" | "zscore" | "minmax" | "ewm" | "bar" | "across"), s :: _ -> from_panel env s
      (* The result has the rows of the first series. *)
      | ("asof" | "fill"), a :: _ :: _ -> from_panel env a
      | "paired", a :: b :: _ -> from_panel env a || from_panel env b
      | _, _ -> false)

(* A bound as Python: a timestamp, or None when the sample has no rows. *)
let rec reach_text : reach -> string = function
  | Sample -> end_
  | Moved (r, by) ->
      if Int64.compare by 0L >= 0 then Printf.sprintf "hto_rt.later(%s, %s)" (reach_text r) (timedelta by)
      else Printf.sprintf "hto_rt.later(%s, -%s)" (reach_text r) (timedelta (Int64.neg by))
  | Barred (r, width, at_start) ->
      Printf.sprintf "hto_rt.bar_end(%s, %s%s)" (reach_text r) (timedelta width)
        (if at_start then ", stamp=\"at_start\"" else "")

let bound_text (b : bound) : string =
  match b with
  | [] -> unchecked "a bar over a panel that has no rows to reach"
  | [ only ] -> reach_text only
  | several -> Printf.sprintf "hto_rt.latest(%s)" (String.concat ", " (List.map reach_text several))

(* Whether the generated function has used the end of the sample, and so
   has to work it out first. Set while the body is written. *)
let uses_end = ref false

(* --- expressions ---

   Python's `+ - * /` and leading minus group the same way as the
   source's, so the same binding strengths apply. One level is added on
   top: the stream a method is called on must be a name or a call, so
   anything else is put in parentheses there. *)

let binop_strength = function Add | Sub -> 1 | Mul | Div -> 2
let neg_strength = 3
let receiver_strength = 4
let binop_text = function Add -> "+" | Sub -> "-" | Mul -> "*" | Div -> "/"

let rec expr_at (env : env) (need : int) (e : expr) : string =
  match e.v with
  | Number s -> number s
  | Var x -> py_name x
  | Duration _ -> unchecked "a duration used as a value"
  | Call (f, args) -> call env f args
  | Neg a -> (
      match kind_of env a with
      | KPanel -> over env a (fun s -> "-" ^ s neg_strength)
      | KNum | KStream | KUniverse ->
          let text = "-" ^ expr_at env neg_strength a in
          if neg_strength < need then "(" ^ text ^ ")" else text)
  | Binop (op, a, b) ->
      let s = binop_strength op in
      let text = over2 env a b (fun x y -> Printf.sprintf "%s %s %s" (x s) (binop_text op) (y (s + 1))) in
      let lifted = match kind_of env e with KPanel -> true | KNum | KStream | KUniverse -> false in
      if s < need && not lifted then "(" ^ text ^ ")" else text

(* The pandas for a function of one series. [body] is given the text of
   that series at whatever binding strength it asks for. For a stream
   that is the stream's own expression. For a panel it is the lambda's
   name, and the whole thing is wrapped so that it runs once for each
   symbol. *)
and over (env : env) (s : expr) (body : (int -> string) -> string) : string =
  match kind_of env s with
  | KPanel ->
      Printf.sprintf "hto_rt.each(%s, lambda %s: %s)" (expr_at env 0 s) one_ (body (fun _ -> one_))
  | KNum | KStream | KUniverse -> body (fun need -> expr_at env need s)

(* The same for a function of two series. A number beside a panel needs
   no pairing: it is the same number for every symbol. [reads] says that
   the function takes its rows from the first series alone and only
   looks things up in the second. *)
and over2 ?(reads = false) (env : env) (a : expr) (b : expr)
    (body : (int -> string) -> (int -> string) -> string) : string =
  let plain (e : expr) (need : int) = expr_at env need e in
  match (kind_of env a, kind_of env b) with
  (* A panel that only reads a stream, as the first series of an `asof`
     or a `fill` does: the result has the panel's rows and the stream
     gives none, so each symbol is handed the whole stream. *)
  | KPanel, KStream when reads ->
      Printf.sprintf "hto_rt.beside(%s, %s, lambda %s, %s: %s)" (expr_at env 0 a) (expr_at env 0 b)
        left_ right_
        (body (fun _ -> left_) (fun _ -> right_))
  | KPanel, (KPanel | KStream) | KStream, KPanel ->
      Printf.sprintf "hto_rt.pair(%s, %s, lambda %s, %s: %s)" (expr_at env 0 a) (expr_at env 0 b)
        left_ right_
        (body (fun _ -> left_) (fun _ -> right_))
  | KPanel, KNum ->
      Printf.sprintf "hto_rt.each(%s, lambda %s: %s)" (expr_at env 0 a) one_
        (body (fun _ -> one_) (plain b))
  | KNum, KPanel ->
      Printf.sprintf "hto_rt.each(%s, lambda %s: %s)" (expr_at env 0 b) one_
        (body (plain a) (fun _ -> one_))
  | (KNum | KStream), (KNum | KStream) -> body (plain a) (plain b)
  | KUniverse, _ | _, KUniverse -> unchecked "a universe used as a series"

and call (env : env) (f : string located) (args : expr list) : string =
  let known = env.known in
  match (f.v, args) with
  (* shift moves every row later by d, and lead moves every row earlier.
     Moving the timestamps is exactly the definition the lag rule was
     argued from. A read of the nearest row would not be. A universe is
     moved the same way: every membership, later or earlier. *)
  | ("shift" | "lead"), [ s; d ] -> (
      let sign = if String.equal f.v "shift" then "" else "-" in
      let by = sign ^ timedelta (duration_value known d) in
      match kind_of env s with
      | KUniverse -> Printf.sprintf "hto_rt.move(%s, %s)" (expr_at env 0 s) by
      | KNum | KStream | KPanel ->
          over env s (fun s -> Printf.sprintf "%s.shift(freq=%s)" (s receiver_strength) by))
  (* A time window in pandas, closed on the right. Trailing covers
     (t - w, t]. Centred covers (t - w/2, t + w/2]. In both, the latest
     row read is the one the lag rule allowed for. *)
  | "rolling", s :: w :: mode :: how :: least ->
      let centre = if String.equal (word mode) "centred" then "center=True, " else "" in
      (* A minimum count is pandas' `min_periods`: a window holding fewer
         values than that gives a missing result. *)
      let least =
        match least with
        | [ { v = Number text; _ } ] -> Some (number text)
        | _ -> None
      in
      over env s (fun s ->
          let window ~(counted : bool) =
            Printf.sprintf "%s.rolling(%s, %sclosed=\"right\"%s)" (s receiver_strength)
              (timedelta (duration_value known w))
              centre
              (match least with Some n when counted -> ", min_periods=" ^ n | _ -> "")
          in
          (* A sum, a mean and a standard deviation go through the runtime
             module, which works each window out from its own rows. pandas
             adds and takes off as the window slides, so its last bits depend
             on every row before the window, and a spread that should be zero
             can come out near 1e-11.

             So does a count with a minimum. For a count, pandas applies
             `min_periods` to the rows in the window, missing or not, which
             is not what a minimum number of values means. *)
          match (word how, least) with
          | "std", _ -> Printf.sprintf "hto_rt.rolling_std(%s)" (window ~counted:true)
          | "count", Some n ->
              Printf.sprintf "hto_rt.rolling_count(%s, %s)" (window ~counted:false) n
          | (("sum" | "mean") as how), _ ->
              Printf.sprintf "hto_rt.rolling_%s(%s)" how (window ~counted:true)
          | how, _ -> window ~counted:true ^ aggregate how)
  (* The rest go through the runtime module. The end stamp for a bar and
     the backward direction for an asof are its defaults, so they are
     written out only when the program chose the other one.

     A panel has its own `bar`. It cannot be the stream's `bar` run for
     each symbol, because where a symbol's bars stop is decided by the
     whole panel. *)
  | "bar", s :: d :: how :: stamp ->
      let stamp =
        match stamp with
        | [ st ] when String.equal (word st) "at_start" -> ", stamp=\"at_start\""
        | _ -> ""
      in
      let width = timedelta (duration_value known d) in
      (match kind_of env s with
      | KPanel ->
          uses_end := true;
          Printf.sprintf "hto_rt.bar_panel(%s, %s, \"%s\", until=%s%s)" (expr_at env 0 s) width
            (word how)
            (bound_text (bound_of env s))
            stamp
      | KNum | KStream | KUniverse ->
          let until =
            if from_panel env s then (
              uses_end := true;
              ", until=" ^ bound_text (bound_of env s))
            else ""
          in
          Printf.sprintf "hto_rt.bar(%s, %s, \"%s\"%s%s)" (expr_at env 0 s) width (word how) until
            stamp)
  | "asof", a :: b :: direction ->
      let direction =
        match direction with
        | [ dir ] when String.equal (word dir) "forward" -> ", direction=\"forward\""
        | _ -> ""
      in
      over2 ~reads:true env a b (fun a b ->
          Printf.sprintf "hto_rt.asof(%s, %s%s)" (a 0) (b 0) direction)
  (* Two series over a window: the runtime module lines them up as a + b
     would and works each window out from its own rows. *)
  | "paired", a :: b :: w :: mode :: how :: least ->
      let width = timedelta (duration_value known w) in
      let centre = if String.equal "centred" (word mode) then ", centred=True" else "" in
      let least =
        match least with
        | [ { v = Number text; _ } ] -> ", at_least=" ^ number text
        | _ -> ""
      in
      over2 env a b (fun a b ->
          Printf.sprintf "hto_rt.paired(%s, %s, %s, \"%s\"%s%s)" (a 0) (b 0) width (word how) centre
            least)
  | (("zscore" | "minmax") as f), [ s; mode ] ->
      over env s (fun s -> Printf.sprintf "hto_rt.%s(%s, \"%s\")" f (s 0) (word mode))
  | "ewm", [ s; h; how ] ->
      let half = timedelta (duration_value known h) in
      over env s (fun s -> Printf.sprintf "hto_rt.ewm(%s, %s, \"%s\")" (s 0) half (word how))
  (* A missing value is a NaN in pandas, and `fillna` replaces exactly
     those. Given a number it puts the number there. Given a second
     stream it puts that stream's value at the same timestamp there, and
     leaves the gap where the second stream has no row. Either way it
     adds no row. *)
  | "fill", [ s; x ] ->
      over2 ~reads:true env s x (fun s x ->
          Printf.sprintf "%s.fillna(%s)" (s receiver_strength) (x 0))
  (* Comparing stocks, and deciding which stocks. Each is one call into
     the runtime module, where its definition is written out. *)
  | "across", [ p; u; how ] ->
      Printf.sprintf "hto_rt.across(%s, %s, \"%s\")" (expr_at env 0 p) (expr_at env 0 u) (word how)
  | ("present" | "ever"), [ p ] -> Printf.sprintf "hto_rt.%s(%s)" f.v (expr_at env 0 p)
  | "top", [ p; { v = Number n; _ } ] ->
      Printf.sprintf "hto_rt.top(%s, %s)" (expr_at env 0 p) (number n)
  | _, _ -> unchecked ("a call to `" ^ f.v ^ "` in this form")

(* The aggregation at the end of a window. `first` and `last` take the
   first and last value that is present, through the runtime module,
   because not every version of pandas has them for windows. *)
and aggregate (how : string) : string =
  match how with
  | "sum" | "mean" | "min" | "max" | "count" -> "." ^ how ^ "()"
  | "first" -> ".apply(hto_rt.first_valid, raw=True)"
  | "last" -> ".apply(hto_rt.last_valid, raw=True)"
  | _ -> unchecked "an unknown aggregation"

let expr (env : env) (e : expr) : string = expr_at env 0 e

(* Source names referenced in value positions of [e], skipping mode words. *)
let rec used_vars (e : expr) : string list =
  match e.v with
  | Number _ | Duration _ -> []
  | Var x -> [ x ]
  | Neg a -> used_vars a
  | Binop (_, a, b) -> used_vars a @ used_vars b
  | Call (f, args) -> (
      match (f.v, args) with
      | ("shift" | "lead" | "rolling" | "bar" | "zscore" | "minmax" | "ewm" | "present" | "ever" | "top"), s :: _ ->
          used_vars s
      | ("asof" | "fill" | "across" | "paired"), a :: b :: _ -> used_vars a @ used_vars b
      | _, _ -> [])

(* --- the program --- *)

(* What the walk over the declarations builds up, in source order. *)
type parts = {
  env : env; (* what each name so far is *)
  params : string list; (* one per input, already as Python names *)
  series_params : string list; (* those of them that are streams or panels *)
  checks : string list; (* one line per stream, panel or universe input *)
  body : (string * string list) list; (* each emitted line and the source names it reads *)
  freeable : string list; (* non-output panel and universe source names, in binding order *)
  features : string list; (* source names *)
  labels : string list;
}

let empty =
  {
    env = { known = Env.empty; kinds = Env.empty; bounds = Env.empty; from_panel = Env.empty };
    params = [];
    series_params = [];
    checks = [];
    body = [];
    freeable = [];
    features = [];
    labels = [];
  }

let is_heavy : Types.t -> bool = function Panel _ | Universe _ -> true | Num | Duration | Stream _ -> false

let assignment (env : env) (name : string located) (body : expr) : string * string list =
  (Printf.sprintf "    %s = %s" (py_name name.v) (expr env body), used_vars body)

(* The name is now in scope as whatever the checker said it is, reaching
   as far as [reach] says. *)
let bind (parts : parts) (name : string located) (ty : Types.t) (reach : bound) (panel : bool) :
    parts =
  match kind_of_type ty with
  | None -> parts
  | Some k ->
      let env = parts.env in
      {
        parts with
        env =
          {
            env with
            kinds = Env.add name.v k env.kinds;
            bounds = Env.add name.v reach env.bounds;
            from_panel = Env.add name.v panel env.from_panel;
          };
      }

(* An input stream or panel reaches the end of the sample. *)
let input_reach : Types.t -> bound = function
  | Stream _ | Panel _ -> [ Sample ]
  | Num | Duration | Universe _ -> []

let decl (parts : parts) ((d, ty) : decl * Types.t) : parts =
  match d.v with
  | Input (name, _) ->
      let param = py_name name.v in
      let check (what : string) (grid : Types.grid) =
        let bar = match grid with Event -> "None" | Bar width -> timedelta width in
        Printf.sprintf "    %s = hto_rt.as_%s(\"%s\", %s, bar=%s)" param what name.v param bar
      in
      let checks =
        match ty with
        | Num | Duration -> parts.checks
        | Stream (grid, _) -> check "stream" grid :: parts.checks
        | Panel (grid, _) -> check "panel" grid :: parts.checks
        | Universe (grid, _) -> check "universe" grid :: parts.checks
      in
      let series_params =
        match ty with
        | Stream _ | Panel _ -> param :: parts.series_params
        | Num | Duration | Universe _ -> parts.series_params
      in
      let is_panel = match ty with Panel _ -> true | Num | Duration | Stream _ | Universe _ -> false in
      let freeable = if is_heavy ty then name.v :: parts.freeable else parts.freeable in
      bind
        { parts with params = param :: parts.params; series_params; checks; freeable }
        name ty (input_reach ty) is_panel
  | Let (name, _, body) -> (
      match ty with
      | Duration ->
          (* A duration is used up at compile time: every place that
             takes one gets its value written in. Nothing is emitted. *)
          let known = parts.env.known in
          let known =
            match body.v with
            | Duration ns -> Env.add name.v ns known
            | Var x -> (
                match Env.find_opt x known with Some ns -> Env.add name.v ns known | None -> known)
            | Number _ | Neg _ | Binop _ | Call _ -> known
          in
          { parts with env = { parts.env with known } }
      | Num | Stream _ | Panel _ | Universe _ ->
          let freeable = if is_heavy ty then name.v :: parts.freeable else parts.freeable in
          bind
            { parts with body = assignment parts.env name body :: parts.body; freeable }
            name ty (bound_of parts.env body) (from_panel parts.env body))
  | Feature (name, body) ->
      bind
        {
          parts with
          body = assignment parts.env name body :: parts.body;
          features = name.v :: parts.features;
        }
        name ty (bound_of parts.env body) (from_panel parts.env body)
  | Label (name, body) ->
      bind
        {
          parts with
          body = assignment parts.env name body :: parts.body;
          labels = name.v :: parts.labels;
        }
        name ty (bound_of parts.env body) (from_panel parts.env body)

(* Free each non-output panel or universe right after the last statement
   that reads it, unless that statement is the final one before return. *)
let with_frees (freeable : string list) (stmts : (string * string list) list) : string list =
  let n = List.length stmts in
  let last_use =
    List.fold_left
      (fun (i, map) (_, used) ->
        let map = List.fold_left (fun m x -> Env.add x i m) map used in
        (i + 1, map))
      (0, Env.empty) stmts
    |> snd
  in
  let dead_at = Array.make n [] in
  List.iter
    (fun name ->
      match Env.find_opt name last_use with
      | Some i when i < n - 1 -> dead_at.(i) <- py_name name :: dead_at.(i)
      | _ -> ())
    freeable;
  List.mapi
    (fun i (line, _) ->
      match List.rev dead_at.(i) with
      | [] -> [ line ]
      | names -> [ line; "    del " ^ String.concat ", " names ])
    stmts
  |> List.flatten

(* {"momentum": momentum, "imbalance": imbalance} *)
let outputs (names : string list) : string =
  "{"
  ^ String.concat ", " (List.rev_map (fun n -> Printf.sprintf "\"%s\": %s" n (py_name n)) names)
  ^ "}"

(* [source] is the name of the .hto file, for the comment at the top. *)
let program ~(source : string) (checked : (decl * Types.t) list) : string =
  uses_end := false;
  let parts = List.fold_left decl empty checked in
  (* The end of the sample is read off the inputs as they arrive, before
     the checks, and only by a program that lays out bars for a panel. *)
  let sample_end =
    if !uses_end then
      [
        Printf.sprintf "    %s = hto_rt.end_of_sample(%s)" end_
          (String.concat ", " (List.rev parts.series_params));
      ]
    else []
  in
  let body_lines = with_frees (List.rev parts.freeable) (List.rev parts.body) in
  let lines =
    [
      Printf.sprintf "# Generated by htoc %s from %s. Do not edit this file:" Version.version source;
      "# change the .hto file and compile it again.";
      "#";
      "# Every feature below was type checked to depend only on data that was";
      "# available at or before its own timestamp, given the lags declared for";
      "# the inputs. Labels are allowed to look ahead.";
      "#";
      "# A stream is a pandas Series indexed by timestamps. A panel is a dict";
      "# from symbol to such a Series. A universe is a dict from symbol to the";
      "# DatetimeIndex of the bars at which that symbol is a member.";
      "import pandas as pd";
      "";
      "import hto_rt";
      "";
      "";
      Printf.sprintf "def run(%s):" (String.concat ", " (List.rev parts.params));
    ]
    @ sample_end @ List.rev parts.checks @ body_lines
    @ [
        "    return {";
        Printf.sprintf "        \"features\": %s," (outputs parts.features);
        Printf.sprintf "        \"labels\": %s," (outputs parts.labels);
        "    }";
      ]
  in
  String.concat "\n" lines ^ "\n"
