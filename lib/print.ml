(* Turn a syntax tree back into source text.

   The output is canonical: one declaration per line, single spaces,
   durations in their canonical spelling, and parentheses only where the
   tree needs them. Printing a program and parsing the result gives back
   the same tree. *)

open Ast

let grid_to_string = function
  | Event -> "event"
  | Bar d -> "bar " ^ Duration.to_string d

let ty_to_string = function
  | TNum -> "Num"
  | TDuration -> "Duration"
  | TStream (g, lag) ->
      Printf.sprintf "Stream[%s, lag %s]" (grid_to_string g) (Duration.to_string lag)
  | TPanel (g, lag) ->
      Printf.sprintf "Panel[%s, lag %s]" (grid_to_string g) (Duration.to_string lag)
  | TUniverse (g, lag) ->
      Printf.sprintf "Universe[%s, lag %s]" (grid_to_string g) (Duration.to_string lag)

let binop_to_string = function Add -> "+" | Sub -> "-" | Mul -> "*" | Div -> "/"

(* Binding strength, matching the %left lines in the grammar. A leading
   minus binds tighter than both. *)
let binop_strength = function Add | Sub -> 1 | Mul | Div -> 2
let neg_strength = 3

(* [expr_at need e] prints [e] in a position that needs binding strength
   of at least [need], adding parentheses when [e] is weaker than that. *)
let rec expr_at (need : int) (e : expr) : string =
  match e.v with
  | Number s -> s
  | Duration d -> Duration.to_string d
  | Var x -> x
  | Call (f, args) ->
      Printf.sprintf "%s(%s)" f.v (String.concat ", " (List.map (expr_at 0) args))
  | Neg a -> "-" ^ expr_at neg_strength a
  | Binop (op, a, b) ->
      let s = binop_strength op in
      (* Left-grouping: the right operand must be strictly stronger, so
         a - (b - c) keeps its parentheses and (a - b) - c loses them. *)
      let text =
        Printf.sprintf "%s %s %s" (expr_at s a) (binop_to_string op) (expr_at (s + 1) b)
      in
      if s < need then "(" ^ text ^ ")" else text

let expr_to_string (e : expr) : string = expr_at 0 e

let decl_to_string (d : decl) : string =
  match d.v with
  | Input (name, t) -> Printf.sprintf "input %s : %s" name.v (ty_to_string t.v)
  | Let (name, None, e) -> Printf.sprintf "let %s = %s" name.v (expr_to_string e)
  | Let (name, Some t, e) ->
      Printf.sprintf "let %s : %s = %s" name.v (ty_to_string t.v) (expr_to_string e)
  | Feature (name, e) -> Printf.sprintf "feature %s = %s" name.v (expr_to_string e)
  | Label (name, e) -> Printf.sprintf "label %s = %s" name.v (expr_to_string e)

let program_to_string (p : program) : string =
  String.concat "" (List.map (fun d -> decl_to_string d ^ "\n") p)

(* --- the same program as a tree, with the source span of every part ---

   This is what the differential test compares, so that a wrong tree or
   a wrong location is caught even when the printed text looks right. *)

let rec expr_lines (indent : int) (e : expr) : string list =
  let head kind =
    Printf.sprintf "%sexpr %s %s" (String.make indent ' ') (Loc.span_to_string e.loc) kind
  in
  let children = List.concat_map (expr_lines (indent + 2)) in
  match e.v with
  | Number s -> [ head ("number " ^ s) ]
  | Duration d -> [ head ("duration " ^ Duration.to_string d) ]
  | Var x -> [ head ("var " ^ x) ]
  | Neg a -> head "neg" :: children [ a ]
  | Binop (op, a, b) -> head ("binop " ^ binop_to_string op) :: children [ a; b ]
  | Call (f, args) ->
      head (Printf.sprintf "call %s %s" f.v (Loc.span_to_string f.loc)) :: children args

let decl_with_locs (d : decl) : string =
  let line label (l : Loc.t) = Printf.sprintf "  %s %s" label (Loc.span_to_string l) in
  let name, ty, body =
    match d.v with
    | Input (name, t) -> (name, Some t, None)
    | Let (name, t, e) -> (name, t, Some e)
    | Feature (name, e) | Label (name, e) -> (name, None, Some e)
  in
  let lines =
    [ decl_to_string d; line "decl" d.loc; line "name" name.loc ]
    @ (match ty with Some t -> [ line "type" t.loc ] | None -> [])
    @ match body with Some e -> expr_lines 2 e | None -> []
  in
  String.concat "" (List.map (fun l -> l ^ "\n") lines)

let program_with_locs (p : program) : string =
  String.concat "" (List.map decl_with_locs p)
